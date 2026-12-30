import test from 'node:test';
import {rememberView,previousView} from '../impact/console/session.js';

test('the browser only persists view preferences and handles unavailable or corrupt storage',t=>{
  const saved=Object.getOwnPropertyDescriptor(globalThis,'localStorage');
  t.after(()=>{
    if(saved)Object.defineProperty(globalThis,'localStorage',saved);
    else delete globalThis.localStorage;
  });
  let value='not valid';
  Object.defineProperty(globalThis,'localStorage',{configurable:true,value:{
    getItem:()=>value,setItem:(key,data)=>{value=data;}
  }});
  assert.deepEqual(previousView(),{});
  rememberView('Customers','7d','production');
  assert.deepEqual(previousView(),{page:'Customers',period:'7d',environment:'production'});
  Object.defineProperty(globalThis,'localStorage',{configurable:true,get(){throw new Error('blocked');}});
  rememberView('Contracts','5m','sandbox');
  assert.deepEqual(previousView(),{});
});
import assert from 'node:assert/strict';
import {example, sampleNames} from '../impact/console/preview.js';
import {monitoring, suggestion} from '../impact/console/monitor.js';

test('overview failures and latency buckets reconcile in every sample period',()=>{
  for(const window of ['1m','5m','15m','1h','24h','7d']){
    const d=example(window), m=d.service.items[0].observed;
    assert.equal(d.issues.reduce((n,p)=>n+p.failures,0),m.failed);
    for(const p of d.issues){
      assert.equal(p.occurrences.reduce((a,b)=>a+b,0),p.failures);
      assert.ok(p.consumers_with_later_success>=0);
    }
    for(const {observed} of [...d.service.items,...d.endpoint.items]){
      assert.equal(observed.latency_distribution.reduce((n,b)=>n+b.requests,0),observed.requests);
    }
    assert.doesNotMatch(plot(d.timeline,'error_rate'),/NaN|undefined/);
  }
});

test('issue and endpoint details escape labels and distinguish missing data from no failures',()=>{
  const esc=s=>String(s).replaceAll('<','&lt;');
  const monitor=monitoring({esc,num:String,pct:String,ms:String,time:String,
    card:(label,body)=>body,action:String,tag:esc,icon:String});
  const d=example('24h'), p=d.issues[0];
  p.operation='GET /<route>';
  p.exception='<error>';
  p.upstream_failures=[{alias:'<dependency>',requests:1}];
  const data={items:[p],start:d.timeline[10].start,end:d.as_of};
  const detail=monitor.issueDetail(data,0,{[p.accounts[0]]:'<account>'},false);
  assert.doesNotMatch(detail+monitor.issueList(data),/<(route|account|error|dependency)>/);
  assert.match(detail,/&lt;account>/);
  assert.match(detail,/Create incident/);
  assert.match(monitor.resource(d.endpoint.items[0]),/HTTP 503/);
  assert.match(monitor.queue(null),/could not load/);
  assert.match(monitor.queue({items:[],requests:0}),/No requests/);
  assert.match(monitor.queue({items:[],requests:15}),/No failures/);
  assert.match(suggestion({status_code:429}),/Retry-After/);
  assert.match(suggestion(p),/upstream/);
});
import {flow, grouped, stats, plot} from '../impact/console/visuals.js';
import {tree} from '../impact/console/reviews.js';
import {facts,healthBand,nextStep,reportOverview,sampleState} from '../impact/console/insights.js';

test('preview totals are consistent across all six time selectors',()=>{
  for(const window of ['1m','5m','15m','1h','24h','7d']){
    const d=example(window);
    for(const metric of ['requests','failed']){
      const sum=rows=>rows.reduce((total,r)=>total+r[metric],0);
      assert.equal(sum(d.timeline.slice(-10)),d.service.items[0].observed[metric]);
      for(const group of ['customer','endpoint']){
        assert.equal(sum(grouped(d.flow.links,group)),sum(d.timeline.slice(-10)));
      }
    }
  }
});

test('flow filters routes by actual pairs, including unmapped observations',()=>{
  const dashboard=example('24h');
  const render=id=>flow({dashboard,names:sampleNames,esc:String,icon:String,focus:{side:0,id},preview:true,label:'Orders'});
  assert.match(render('atlas'),/54,400 requests/);
  assert.match(render('atlas'),/41,200 of 63,360/);
  assert.match(render('atlas'),/0 of 32,280/);
  dashboard.flow.links=[{customer:null,endpoint:'GET /test',requests:8,failed:1}];
  assert.match(render(null),/Unmapped/);
});

test('missing buckets do not imply health or interpolate traffic',()=>{
  const d=example('5m');
  d.timeline.forEach(m=>m.requests=0);
  d.service.items[0].observed={requests:0,p95_ms:null};
  assert.doesNotMatch(stats(d,String),/NaN|Infinity|100.00%/);
  assert.match(plot(d.timeline,'requests'),/No requests/);
  d.timeline[3].requests=5;
  d.timeline[7].requests=10;
  assert.doesNotMatch(plot(d.timeline,'requests'),/NaN|Infinity| C[0-9]/);
});

test('schema trees escape keys and values and cap deep or broad documents',()=>{
  const esc=x=>x.replaceAll('<','&lt;');
  const cycle={'<svg>':'<script>'};
  cycle.loop=cycle;
  assert.doesNotMatch(tree(cycle,esc),/<svg>|<script>/);
  assert.ok(tree(Array(9000).fill('x'),esc).length<50000);
});

const esc=x=>String(x).replaceAll('<','&lt;');
function health(requests,minimum_samples=20,score=null){
  return {observed:{requests,failed:0,coverage:{minimum_samples}},baseline:{requests:0},
    health:{score,status:score==null?'insufficient_data':'healthy',active_incidents:0}};
}

test('health explains the actual policy for each scope and distinguishes missing signals',()=>{
  assert.equal(sampleState(health(0)).title,'Waiting for API traffic');
  assert.equal(sampleState(health(12)).need,8);
  assert.equal(sampleState(health(12,37)).need,25);
  assert.match(sampleState(health(20)).detail,/weights/);
  assert.match(sampleState(health(20,20,93)).detail,/previous window needs 20/);
  for(const pair of example('1m').endpoint.items){
    assert.equal(pair.health.score===null,pair.observed.requests<20);
  }
});

test('empty production shows setup and a wider window without offering synthetic traffic',()=>{
  const options={esc,action:label=>label,windowLabel:'Last day',windowKey:'24h',production:true,demo:true};
  const html=healthBand(health(0),options);
  assert.match(html,/Set up collector/);
  assert.doesNotMatch(healthBand(health(1),options),/Set up collector/);
  assert.match(healthBand(health(1),options),/View endpoints/);
  assert.match(html,/Try 7 days/);
  assert.doesNotMatch(html,/Run traffic test|insufficient.data|NaN|Infinity/i);
  assert.doesNotMatch(healthBand(health(5),{...options,windowKey:'7d'}),/Try 7 days|Try 24 hours/);
});

test('nested evidence renders escaped values with units and human labels',()=>{
  const output=facts('Evidence',{metrics:{p95_ms:45,error_rate:0.02,status:'insufficient_data'},'<svg>':['<script>',false,null]},esc);
  assert.match(output,/45 ms/);
  assert.match(output,/2.00%/);
  assert.match(output,/Waiting for requests/);
  assert.doesNotMatch(output,/<script>|<svg>|\[object Object\]|<pre>|insufficient_data|\{"metrics"/);
});

test('advice distinguishes optional additions, request requirements, removals and type changes',()=>{
  const change={change_type:'response_property_removed',breaking:true,schema_location:'response'};
  assert.match(nextStep(change),/Keep returning/);
  assert.match(nextStep({...change,schema_location:'request',change_type:'request_property_became_required'}),/optional first/);
  assert.match(nextStep({...change,change_type:'response_type_changed'}),/existing type/);
  assert.match(nextStep({...change,change_type:'response_property_added',breaking:false}),/client tests/);
  const html=reportOverview({findings:[{change:{...change,method:'GET',path_template:'/<svg>'}}],
    finding_count:1,analysis_status:'complete',observed_consumers_in_window:0},{esc,tag:esc,time:()=>''});
  assert.match(html,/Customer impact is unknown/);
  assert.match(html,/Suggested changes/);
  assert.doesNotMatch(html,/<svg>|<pre>|undefined/);
});
