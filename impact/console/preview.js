// Public, read-only example. No credentials, persistence, telemetry or network writes.
export const sampleNames = {atlas:'Atlas Supply', nova:'Nova Retail', orbit:'Orbit Labs'};
const endpoints = ['GET /orders/{id}', 'POST /orders', 'GET /shipments'];
const minutes = {'1m':1,'5m':5,'15m':15,'1h':60,'24h':1440,'7d':10080};
function metrics(requests,failed,p95_ms){
  // Derive the illustrative histogram and percentiles from the same request total.
  const upper=[50,100,250,500,1000,2500,null], cumulative=[.23,.71,.991,.996,.998,.999,1];
  const latency_distribution=upper.map((upper_ms,i)=>({upper_ms,
    requests:Math.round(requests*cumulative[i])-Math.round(requests*(cumulative[i-1]||0))}));
  return {latency_distribution,p50_ms:75,p90_ms:p95_ms-7,requests,failed,successful:requests-failed,errors_5xx:failed,success_rate:1-failed/requests,
    error_rate:failed/requests,rate_5xx:failed/requests,p95_ms,p99_ms:p95_ms+58,
    coverage:{identified:requests,mapped:requests,minimum_samples:20,sufficient_samples:requests>=20},failed_endpoints:[],status_codes:{200:requests-failed,503:failed}};
}
export function example(window,now=Date.now()){
  const span=minutes[window]*60000, scale=minutes[window]/1440;
  const links=[[0,0,41200,108],[0,1,13200,42],[1,0,22160,32],[1,2,18760,16],[2,1,19640,55],[2,2,13520,19]]
    .map(([i,j,n,f])=>({customer:Object.keys(sampleNames)[i],endpoint:endpoints[j],requests:Math.round(n*scale),failed:Math.round(f*scale)}));
  const sum=(items,key)=>items.reduce((n,v)=>n+v[key],0);
  const group=(key,subjects)=>({items:subjects.map((subject,i)=>{
    const pairs=links.filter(l=>!key||l[key]===subject);
    const n=sum(pairs,'requests'), f=sum(pairs,'failed');
    const observed=metrics(n,f,[142,109,171][i]);
    observed.unique_customers=new Set(pairs.map(l=>l.customer)).size;
    observed.affected_customers=new Set(pairs.filter(l=>l.failed).map(l=>l.customer)).size;
    observed.failed_endpoints=[...new Set(pairs.filter(l=>l.failed).map(l=>l.endpoint))];
    return {subject,observed,baseline:metrics(Math.round(n/1.184),Math.round(n*.003),155),
      health:n>=20?{status:'healthy',score:98,active_incidents:0}:{status:'insufficient_data',score:null,active_incidents:0},
      comparable:n>=20&&Math.round(n/1.184)>=20,open_incident_ids:[],slow_endpoints:[]};
  })});
  const service=group(null,['service']);
  const weights=[38,39,27,54,49,68,58,72,52,64,48,64,39,69,57,84,58,75,56,86];
  const delays=[174,146,160,134,166,155,143,155,136,168,167,148,151,132,164,139,144,120,147,129];
  const errors=[7,12,5,4,7,10,5,12,9,11,4,10,6,8,5,6,3,8,4,4];
  function split(values,i,total){
    const set=values.slice(i<10?0:10,i<10?10:20);
    const n=last=>Math.round(total*set.slice(0,last).reduce((a,b)=>a+b,0)/set.reduce((a,b)=>a+b));
    return n(i%10+1)-n(i%10);
  }
  const timeline=weights.map((_,i)=>{
    const m=i<10?service.items[0].baseline:service.items[0].observed;
    return {...metrics(split(weights,i,m.requests),split(errors,i,m.failed),delays[i]),
      start:new Date(now-(20-i)*span/10).toISOString(),end:new Date(now-(19-i)*span/10).toISOString()};
  });
  const endpoint=group('endpoint',endpoints);
  const issues=endpoint.items.filter(r=>r.observed.failed).map(({subject,observed,baseline})=>{
    const accounts=links.filter(l=>l.endpoint===subject&&l.failed).map(l=>l.customer);
    const occurrences=Array.from({length:10},(_,i)=>split(errors,10+i,observed.failed));
    return {operation:subject,api_version:'v2',status_code:503,category:'http_503',failures:observed.failed,
      requests:observed.requests,previous_failures:baseline.failed,previous_requests:baseline.requests,
      affected_accounts:accounts.length,accounts,occurrences,absent_from_previous_window:false,
      first_seen:timeline[10+occurrences.findIndex(Boolean)].start,last_seen:timeline[10+occurrences.findLastIndex(Boolean)].end,
      consumers_without_later_success:1,consumers_with_later_success:accounts.length-1,unattributed_failures:0,
      upstream_failures:subject===endpoints[0]?[{alias:'shipping',requests:Math.ceil(observed.failed*.4)}]:[]};
  }).sort((a,b)=>b.failures-a.failures);
  return {service,issues,flow:{links,omitted_requests:0},timeline,customer:group('customer',Object.keys(sampleNames)),
    endpoint,as_of:new Date(now).toISOString(),active_anomalies:[],open_incidents:[]};
}
export const examples=[
  ['Remove tracking_code','GET /orders/{id}','tracking_code','Removed property','Breaking',2],
  ['Require shipping address','POST /orders','address','Required property','Breaking',2],
  ['Add delivery estimate','GET /shipments','estimated_delivery','Added property','Compatible',0]
];
