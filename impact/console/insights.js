// Presentation only. Always use the threshold and evidence from the selected window.
const labels={
  insufficient_data:'Waiting for requests',insufficient_telemetry:'Needs field observations',
  insufficient_evidence:'Needs verification',confirmed_dependency:'Confirmed use',
  observed_in_response:'Field received',observed_in_request:'Field sent',not_observed:'No recent observation',
  p95_ms:'P95 latency',p99_ms:'P99 latency',p90_ms:'P90 latency',p50_ms:'Median latency',
  rate_5xx:'Server error rate',rate_4xx:'Client error rate',active_incidents:'Open incidents',
  would_fail:'Would fail validation',baseline_valid:'Valid against baseline',low_sample:'Small sample',
  coverage:'Monitoring coverage',sla_compliance:'SLA assessment',min_sample_rate:'Lowest sampling rate',
  max_sample_rate:'Highest sampling rate',minimum_samples:'Requests needed',sufficient_samples:'Threshold met'
};
export function readable(key){
  if(Object.hasOwn(labels,key))return labels[key];
  const text=String(key).replaceAll('_',' ');
  return text.charAt(0).toUpperCase()+text.slice(1);
}

export function sampleState({observed:o,health:h,baseline:b}){
  const goal=o.coverage.minimum_samples;
  const need=Math.max(0,goal-o.requests);
  if(need)return {title:o.requests?'Building a health score':'Waiting for API traffic',need,
    label:o.requests?`${need.toLocaleString()} more needed`:'No traffic',
    detail:`We need ${goal.toLocaleString()} requests in this window to score health. ${o.requests?'Keep the collector running or try a longer window.':'Check the service ID, ingestion key and environment. Call a monitored route, then refresh.'}`};
  if(h.score==null)return {title:'Health score unavailable',label:'Check policy',need:0,
    detail:'The sample threshold is met. Check the weights in your monitoring policy and make sure a measured signal has a positive weight.'};
  const short=Math.max(0,goal-(b?.requests??0));
  return {title:h.status==='degraded'?'Review API failures and latency':'API health is within policy',
    label:readable(h.status),need:0,detail:short?
      `The previous window needs ${short.toLocaleString()} more requests for a trend comparison. Try a longer window.`:
      `${o.failed.toLocaleString()} failed requests · ${h.active_incidents} open incidents. Health is a heuristic for this window.`};
}

export function nextStep(change){
  const type=change.change_type.toLowerCase(), area=change.schema_location;
  if(!change.breaking)return 'Check the new contract against client tests before releasing.';
  if(/endpoint|operation|method/.test(type)&&/remov|delet/.test(type))
    return 'Keep the old route available until active callers have moved to its replacement.';
  if(/enum/.test(type))return 'Keep existing values valid and test clients with every new value.';
  if(/type|format/.test(type)&&!type.includes('content'))
    return 'Keep the existing type. Introduce a separate field for the new format and migrate clients first.';
  if(/required/.test(type)&&area==='request')return 'Accept the field as optional first. Verify callers send it before requiring it.';
  if(/status|content_type/.test(type))return 'Support the existing response status and media type until clients handle the replacement.';
  if(/remov|delet/.test(type))return area==='request'?
    'Keep accepting the old field while callers update their requests.':
    'Keep returning this field while clients switch. Confirm usage before removing it.';
  return 'Run a client test against the proposed contract and review the affected consumers.';
}

function valueText(key,value){
  if(value==null)return 'Not recorded';
  if(typeof value==='boolean')return value?'Yes':'No';
  if(typeof value==='number'){
    if(key.endsWith('_ms'))return Math.round(value).toLocaleString()+' ms';
    if(key.endsWith('_rate')||/^rate_[45]xx$/.test(key)||key==='availability')return (100*value).toFixed(2)+'%';
    return value.toLocaleString(undefined,{maximumFractionDigits:4});
  }
  if(typeof value==='string'&&/^\d{4}-\d\d-\d\dT/.test(value)&&Number.isFinite(Date.parse(value)))return new Date(value).toLocaleString();
  return Object.hasOwn(labels,value)?labels[value]:String(value);
}

// Nested drill-downs for incident evidence, validation results and migration tasks.
export function facts(title,data,esc){
  let left=160;
  function rows(obj,depth){
    const list=Array.isArray(obj),children=[];
    for(const [key,v] of Object.entries(obj)){
      if(--left<0){children.push('<p>Showing the first 160 details.</p>');break;}
      const name=list?`Item ${Number(key)+1}`:readable(key);
      if(v!==null&&typeof v==='object'){
        if(!Object.keys(v).length)continue;
        children.push(`<details><summary>${esc(name)}</summary>${depth<6?rows(v,depth+1):'More detail available in the API.'}</details>`);
        if(left<0)break;
      }else children.push(`<div class="fact"><span>${esc(name)}</span><strong>${esc(valueText(key,v))}</strong></div>`);
    }
    return children.join('')||'<p>No observations recorded.</p>';
  }
  return `<details class="facts"><summary>${esc(title)}</summary>${rows(data??{},0)}</details>`;
}

export function healthBand(pair,{esc,action,icon,windowLabel,windowKey,production,demo}){
  const {observed:o,health:h}=pair;
  const state=sampleState(pair), goal=o.coverage.minimum_samples;
  const score=h.score==null?null:Math.round(h.score);
  const pct=score??Math.min(100,100*o.requests/goal);
  const wider=windowKey==='7d'?'':action(windowKey==='24h'?'Try 7 days':'Try 24 hours','widen',windowKey==='24h'?'7d':'24h');
  const setup=production?(o.requests?action('View endpoints','endpoints'):action('Set up collector','page','Connect')):
    demo?action('Run traffic test','test'):action('Check test API','page','Workspace');
  const check=score==null?`${state.need?setup+wider:action('Review settings','page','Workspace')}`:
    action(h.status==='degraded'?'Investigate failures':'View endpoints',h.status==='degraded'?'page':'endpoints','Investigate');
  return `<section aria-label="Health summary" class="health-band ${score==null?'pending':h.status==='degraded'?'attention':'ok'}">
    <svg class="tide" aria-hidden="true" viewBox="0 0 560 120" preserveAspectRatio="none" fill="none" stroke="#c0faff" stroke-opacity=".27">
      ${Array.from({length:22},(_,i)=>`<path d="M0 ${44+i*5} C120 ${215-i*6} 224 ${-70+i*6} 350 ${53+i*2} S515 ${120-i*8} 570 ${50-i*5}"/>`).join('')}
    </svg>
    <div class="gauge"><svg viewBox="0 0 82 82" aria-hidden="true"><circle cx="41" cy="41" r="36"/><circle cx="41" cy="41" r="36" pathLength="100" stroke-dasharray="${pct} 100"/></svg>
    <strong>${score??o.requests.toLocaleString()}</strong><small>${score==null?'of '+goal:'of 100'}</small></div>
    <div class="signal"><small>${score==null?'Request coverage':'Health score'} · ${esc(windowLabel)}</small>
    <h2>${state.title}</h2><p>${state.detail}</p></div>
    <div class="health-actions">${check}</div>
  </section>`;
}

export function reportOverview(r,{esc,tag,time}){
  const breaking=r.findings.filter(f=>f.change.breaking);
  const counts=r.review_counts;
  const rows=[['Contract changes',r.finding_count],['Potentially breaking',breaking.length],
    ['Consumers observed',r.observed_consumers_in_window],['Confirmed users',counts?.confirmed_consumers]];
  const recommendations=breaking.map(f=>{
    const c=f.change;
    const evidence=f.confidence?.consumers_with_stale_evidence?'Refresh stale observations and rerun the report.':
      f.confidence?.assessment==='insufficient_telemetry'?'Collect field presence on this operation and rerun the report.':'';
    return `<li><div>${tag(c.method)} <code>${esc(c.path_template)}</code> ${c.field_path?`<code>${esc(c.field_path)}</code>`:''}</div>
      <b>${esc(readable(c.change_type))}</b><p>${esc(nextStep(c))} ${evidence}</p></li>`;
  });
  return `<article class="card summary-card">
    <header><h2>${esc(r.baseline_version||'Baseline')} → ${esc(r.candidate_version||'Candidate')}</h2>${tag(r.analysis_status==='complete'?'Analyzed':'Partial analysis',r.analysis_status==='complete'?'':'amber')}</header>
    <div class="summary-values">${rows.map(([label,value])=>`<div><small>${label}</small><b>${value==null?'Unknown':value.toLocaleString()}</b></div>`).join('')}</div>
    <div class="pad"><p>${time(r.window_start)} – ${time(r.window_end)} · ${r.last_successful_ingestion_at?'Last ingestion '+time(r.last_successful_ingestion_at):'No ingestion timestamp in this snapshot'}</p>
    ${!r.observed_consumers_in_window?'<p class="hint">Customer impact is unknown. Configure field collection on an authenticated route, then run a new comparison. An empty report cannot establish safety.</p>':''}
    ${r.analysis_status!=='complete'?`<p class="hint">${esc(r.analysis_gaps?.join(' · ')||'Reanalyze this contract to check coverage.')}</p>`:''}
    ${recommendations.length?`<h3>Suggested changes</h3><ol class="advice">${recommendations.slice(0,3).join('')}</ol>${recommendations.length>3?`<details><summary>Show ${recommendations.length-3} more</summary><ol class="advice">${recommendations.slice(3).join('')}</ol></details>`:''}`:''}
    </div></article>`;
}
