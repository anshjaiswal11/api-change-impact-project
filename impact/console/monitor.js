// Presentation helpers for the service overview and issue inbox.
export function suggestion(issue){
  const code=issue.status_code;
  if(code===401||code===403)return 'Check credential expiry and route permissions for the affected clients.';
  if(code===429)return 'Review request limits and client retry intervals. Check whether clients respect Retry-After.';
  if(code===400||code===422)return 'Compare the request schema with the last deployed version and check validation rules.';
  if(code===404)return 'Check the deployed route and API version against the paths used by clients.';
  if(issue.upstream_failures.length)return 'Check the upstream services below for simultaneous failures. Timing alone cannot establish the cause.';
  if(issue.category==='timeout'||code===504)return 'Check slow dependencies and compare latency against the request timeout.';
  if(code>=500||!code)return 'Compare recent deployments and check application logs for this route around the last occurrence.';
  return 'Review the status code and request contract with the affected clients.';
}

export function monitoring({esc,num,pct,ms,time,card,action,tag,icon}){
  function bars(values,labels,tone=''){
    const peak=Math.max(1,...values);
    return `<span class="mini-bars ${tone}" role="img" aria-label="${esc(labels.join(', '))}">${values.map((n,i)=>
      `<svg viewBox="0 0 10 32" preserveAspectRatio="none"><title>${esc(labels[i])}</title><rect x="0" y="${31-29*n/peak}" width="10" height="${1+29*n/peak}" rx="1.7" opacity="${n?1:0.18}"/></svg>`).join('')}</span>`;
  }
  function issueTitle(issue){
    const cause=issue.exception||({timeout:'Timeout',connection:'Connection failure',application:'Application error'})[issue.category];
    return [issue.status_code?'HTTP '+issue.status_code:'',cause].filter(Boolean).join(' · ')||'Request failure';
  }
  function badge(issue){
    if(issue.absent_from_previous_window)return tag('New','amber');
    if(issue.previous_failures)return tag('Recurring');
    return tag('Limited baseline');
  }
  function frequency(issue,start,end){
    const values=issue.occurrences, from=Date.parse(start), width=(Date.parse(end)-from)/values.length;
    return bars(values,values.map((n,i)=>time(from+i*width)+' · '+num(n)+' failures'),'rose');
  }
  function issueList(data,small=false){
    if(!data)return '<div class="empty">Issue details could not load. Refresh or choose a shorter window.</div>';
    if(!data.items.length)return `<div class="empty">${data.requests?'No failures match this view.':'No requests in this period. Check the collector or try a longer window.'}</div>`;
    return `<div class="issue-list ${small?'compact':''}">${data.items.map((p,i)=>
      `<button class="issue-row" data-cmd="issue" data-id="${i}">
      <span class="error-mark ${p.status_code>=400&&p.status_code<500?'client':''}">${icon('Incidents')}</span>
      <span class="issue-title"><strong>${esc(issueTitle(p))}</strong>${small?'':badge(p)}
      <code>${esc(p.operation)}</code>${small?'':`<small>${esc(p.api_version||'Unversioned')} · Last seen ${time(p.last_seen)}</small>`}</span>
      ${frequency(p,data.start,data.end)}
      <span class="issue-count"><b>${num(p.failures)}</b><small>failures</small></span>
      ${small?'':`<span class="issue-count"><b>${num(p.affected_accounts)}</b><small>accounts</small></span>`}
      ${icon('Arrow')}</button>`).join('')}</div>`;
  }
  function queue(data){
    return card('Issues'+(data?' · '+num(data.total):''),issueList(data,true),action('View all','page','Issues'));
  }
  function values(pairs){
    return `<dl class="monitor-values">${pairs.map(([label,value])=>`<div><dt>${esc(label)}</dt><dd>${esc(value)}</dd></div>`).join('')}</dl>`;
  }
  function issueDetail(data,index,names,preview){
    const p=data.items[index];
    const upstream=p.upstream_failures;
    const mapped=p.accounts.map(id=>esc(names[id]||id));
    return `<div class="drawer-body"><div class="row">${tag(issueTitle(p),'red')}${badge(p)}</div>
      <h2>${esc(p.operation)}</h2><p>${esc(p.api_version||'Unversioned')}${p.fingerprint?' · Group '+esc(p.fingerprint.slice(0,12)):''}</p>
      <div class="recommend"><b>What to check</b><p>${esc(suggestion(p))}</p></div>
      <h3>Failures over time</h3>${frequency(p,data.start,data.end)}
      <div class="row muted"><span>${time(data.start)}</span><span>${time(data.end)}</span></div>
      ${values([['Failures',num(p.failures)+' / '+num(p.requests)],['Previous period',p.previous_requests?num(p.previous_failures)+' / '+num(p.previous_requests):'No requests'],['First in window',time(p.first_seen)],['Last in window',time(p.last_seen)]])}
      ${p.absent_from_previous_window?'<p>New means absent from the preceding period with sufficient baseline traffic.</p>':''}
      <h3>Customer impact</h3>
      <p>${mapped.length?mapped.join(', ')+(p.affected_accounts>20?' and '+num(p.affected_accounts-20)+' more':''):'No mapped customers for these failures. Check identity mapping before inferring impact.'}</p>
      ${values([['Consumers with a later 2xx',num(p.consumers_with_later_success)],['Without a later 2xx',num(p.consumers_without_later_success)]])}
      <p>${num(p.unattributed_failures)} failures without a consumer ID. A later success on this route and version can indicate recovery. Confirm resolution separately.</p>
      ${upstream.length?`<h3>Upstream errors on these requests</h3>${values(upstream.map(row=>[row.alias,num(row.requests)]))}`:''}
      <div class="controls">${preview?action('Create workspace','join'):action('Create incident','issue-create',index)}${action('View customers','customers')}</div></div>`;
  }
  function distribution(m){
    const buckets=m.latency_distribution;
    if(!buckets||!m.requests)return '<p>No latency samples for this period.</p>';
    const labels=buckets.map((b,i)=>(i?buckets[i-1].upper_ms+'–':'0–')+(b.upper_ms??'∞')+' ms');
    return `<div class="latency-bars">${buckets.map((b,i)=>`<div><span>${labels[i]}</span><progress max="${m.requests}" value="${b.requests}" aria-label="${labels[i]}"></progress><b>${num(b.requests)}</b></div>`).join('')}</div>`;
  }
  function resource(pair){
    const m=pair.observed;
    return `<div class="drawer-body"><h2>${esc(pair.subject)}</h2>
      ${values([['Requests',num(m.requests)],['Failures',num(m.failed)],['Customers',num(m.unique_customers)],['Affected accounts',num(m.affected_customers)]])}
      <h3>Latency distribution</h3>${distribution(m)}
      ${values([['Median',ms(m.p50_ms)],['P90',ms(m.p90_ms)],['P95',ms(m.p95_ms)],['P99',ms(m.p99_ms)]])}
      <p>95% of requests finished within the P95 time. The slowest 1% can exceed P99.</p>
      <h3>Responses</h3>${values(Object.entries(m.status_codes).map(([code,n])=>['HTTP '+code,num(n)]))}
      ${m.failed?action('See related issues','related',pair.subject):''}</div>`;
  }
  return {issueList,issueDetail,queue,resource,distribution,issueTitle};
}
