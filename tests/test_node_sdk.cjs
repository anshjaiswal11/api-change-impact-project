const {test} = require('node:test');
const assert = require('node:assert/strict');
const {createRequire} = require('node:module');
const http = require('node:http');
const {once} = require('node:events');
const {randomUUID} = require('node:crypto');
const load = createRequire(require.resolve('../integrations/express'));
const {monitor} = load('./index.js');

async function server(t,handle) {
  const srv=http.createServer(handle);
  srv.listen(0,'127.0.0.1');
  await once(srv,'listening');
  t.after(()=>{ srv.closeAllConnections(); srv.close(); });
  return 'http://127.0.0.1:'+srv.address().port;
}
async function sink(t,fail=false) {
  const events=[], attempts=[];
  const impactUrl=await server(t,async(req,res)=>{
    let data='';
    for await (const chunk of req) data+=chunk;
    attempts.push(data);
    if (fail && attempts.length===1) return res.writeHead(503).end();
    events.push(...JSON.parse(data).events);
    res.end('{}');
  });
  return {config:{impactUrl,serviceId:'orders',ingestToken:'private-test-credential',environment:'sandbox'},events,attempts};
}
for (const lib of ['express4','express5']){
  test(lib+' auto discovery, nested mounts, redaction, grouping and retries',async t=>{
    const express=load(lib), app=express(), router=express.Router();
    const {config,events,attempts}=await sink(t,true);
    const agent=monitor(app,{...config,accountId:req=>req.account,identityKey:'private-test-identity-key'});
    assert.throws(()=>monitor(app,config));
    router.get('/orders/:id',(req,res)=>{req.account='private-id';res.send('private-result');});
    app.use('/accounts/:account',router);
    app.post('/fail',(req,res,next)=>next(new TypeError('private-message')));
    app.use(agent.errors);
    app.use((err,req,res,next)=>res.status(500).send('safe'));
    const url=await server(t,app);
    assert.equal(await (await fetch(url+'/accounts/private-tenant/orders/private-param?q=private-search')).text(),'private-result');
    assert.equal((await fetch(url+'/private-notfound')).status,404);
    for(let i=0;i<2;i++) assert.equal((await fetch(url+'/fail',{method:'POST',body:'private-body'})).status,500);
    await agent.close();
    assert.equal(attempts[0],attempts[1]);
    assert.equal(events.length,4);
    assert.equal(events[0].path_template,'/accounts/{account}/orders/{id}');
    assert.match(events[0].consumer_id,/^acct_[a-f0-9]{40}$/);
    assert.equal(events[1].diagnostics.route_source,'unmatched');
    assert.equal(events[2].diagnostics.exception,'TypeError');
    assert.match(events[2].diagnostics.fingerprint,/^[a-f0-9]{64}$/);
    assert.equal(events[2].diagnostics.fingerprint,events[3].diagnostics.fingerprint);
    assert.doesNotMatch(JSON.stringify(events),/private-|http:|Error:|node_modules/);
    assert.equal(agent.stats().pending,0);
  });
}
test('Fastify paths and automatic error groups',async t=>{
  const app=load('fastify')();
  const {config,events}=await sink(t);
  const agent=monitor(app,config);
  app.get('/shops/:shop/items/:id',async()=>{throw new RangeError('customer-secret');});
  const url=await app.listen({port:0,host:'127.0.0.1'});
  t.after(()=>app.close());
  assert.equal((await fetch(url+'/shops/private/items/123')).status,500);
  assert.equal((await fetch(url+'/unknown-secret')).status,404);
  await agent.close();
  assert.equal(events.length,2);
  assert.equal(events[0].path_template,'/shops/{shop}/items/{id}');
  assert.equal(events[0].diagnostics.exception,'RangeError');
  assert.equal(events[1].diagnostics.route_source,'unmatched');
  assert.doesNotMatch(JSON.stringify(events),/secret|private/);
});
test('per-request dependency correlation under concurrency, no URLs or cross-talk',async t=>{
  const upstream=await server(t,(req,res)=>res.writeHead(req.url.includes('fault')?503:200).end());
  const {config,events}=await sink(t);
  const app=load('express5')();
  const agent=monitor(app,{...config,dependencies:{carrier:upstream},consumerId:req=>req.id});
  app.get('/sync/:id',async(req,res)=>{
    const broken=req.params.id==='fault';
    req.id=broken?'alpha':'beta';
    const response=await fetch(upstream+'/private-'+req.params.id);
    await response.text();
    res.sendStatus(broken?502:200);
  });
  app.get('/retry',async(req,res)=>{
    await Promise.all(Array.from({length:12},()=>new Promise((resolve,reject)=>{
      http.get(upstream+'/private-fault',r=>{
        r.once('end',resolve).once('error',reject);
        r.resume();
      }).once('error',reject);
    })));
    res.sendStatus(200);
  });
  const url=await server(t,app);
  await Promise.all(Array.from({length:40},(_,i)=>fetch(url+'/sync/'+(i%2?'fault':'healthy'))));
  await fetch(url+'/retry');
  await agent.flush();
  await agent.close();
  assert.equal(events.length,41);
  for(const e of events.slice(0,40)){
    assert.equal(e.diagnostics.dependencies.length,1);
    const [dep]=e.diagnostics.dependencies;
    assert.equal(dep.alias,'carrier');
    assert.equal(dep.status_code,e.consumer_id==='alpha'?503:200);
  }
  assert.equal(events.at(-1).diagnostics.dependencies.length,8);
  assert.equal(events.at(-1).diagnostics.omitted_calls,4);
  // A duration such as 127.025 ms also starts with "127.0". Check the actual host.
  assert.doesNotMatch(JSON.stringify(events),/private-|127\.0\.0\.1|localhost|https?:\/\/|fault|healthy/);
});
test('configuration rejects unsafe destinations and raw IDs without pseudonymization',async t=>{
  const {config}=await sink(t);
  const app=load('express5')();
  for(const impactUrl of ['http://example.test','https://name:secret@example.test','https://example.test/?token=x']){
    assert.throws(()=>monitor(app,{...config,impactUrl}));
  }
  assert.throws(()=>monitor(app,{...config,accountId:req=>req.user,identityKey:'short'}));
  assert.throws(()=>monitor(app,{...config,dependencies:{bad:config.impactUrl}}));
  assert.throws(()=>monitor(app,{...config,sampleRate:1.1}));
});

test('disabled sampling leaves HTTP responses unchanged',async t=>{
  const {config,events}=await sink(t);
  const app=load('express4')();
  const agent=monitor(app,{...config,sampleRate:0});
  app.get('/hello',(req,res)=>res.send('world'));
  const url=await server(t,app);
  assert.equal(await (await fetch(url+'/hello')).text(),'world');
  await agent.close();
  assert.deepEqual(events,[]);
});

test('native HTTP and queue pressure never expose fallback URLs',async t=>{
  const {config,events}=await sink(t);
  const srv=http.createServer((req,res)=>res.end('ok'));
  const agent=monitor(srv,{...config,maxPending:1,consumerId:()=>{throw new Error('private')}});
  srv.listen(0,'127.0.0.1');await once(srv,'listening');t.after(()=>srv.close());
  await Promise.all(Array.from({length:15},()=>fetch('http://127.0.0.1:'+srv.address().port+'/private')));
  await agent.close();
  assert.ok(agent.stats().dropped>0);
  assert.equal(events.length+agent.stats().dropped,15);
  assert.equal(events[0].path_template,'/__unmatched__');
  assert.doesNotMatch(JSON.stringify(events),/private/);
});
test('local reviewed checks deduplicate overlapping failures and never export values',async t=>{
  const {config,events}=await sink(t);
  const app=load('express5')();
  const review={service_id:'orders',environment:'sandbox',version:1,bundle_id:randomUUID(),revision:'e'.repeat(40),
    sample_rate:1,issued_at:new Date(Date.now()-5000).toISOString(),expires_at:new Date(Date.now()+60000).toISOString(),
    method:'POST',path_template:'/orders',baseline_digest:'a'.repeat(64),candidate_digest:'b'.repeat(64),
    rules:[{change_id:'c'.repeat(64),source:'json',field:'/name',check:'maxLength',before:20,after:3},
      {change_id:'d'.repeat(64),source:'header',field:'/x-version',check:'required'}]};
  assert.throws(()=>monitor(app,{...config,review:{...review,service_id:'other'}}));
  const agent=monitor(app,{...config,review,consumerId:()=> 'alpha'});
  app.use(load('express5').json());
  app.post('/orders',(req,res)=>res.status(req.body.status).json(req.body));
  const url=await server(t,app);
  for(const status of [200,200,422]) {
    const body=JSON.stringify({name:'private-field',status});
    const response=await fetch(url+'/orders',{method:'POST',body,headers:{'content-type':'application/json'}});
    assert.equal(response.status,status);assert.equal(await response.text(),body);
  }
  await agent.close();
  const counts=events.filter(e=>e.counts);
  // Requests may cross a minute boundary or a scheduled batch flush.
  assert.equal(counts.reduce((n,e)=>n+e.counts.baseline_valid,0),2);
  assert.equal(counts.reduce((n,e)=>n+e.counts.would_fail,0),2);
  for(const e of counts){
    assert.equal(Object.keys(e.counts.by_rule).length,2);
    for(const rule of review.rules)assert.equal(e.counts.by_rule[rule.change_id],e.counts.baseline_valid);
  }
  assert.doesNotMatch(JSON.stringify(events),/private-field|x-version/);
});

test('ten JSON calls count once across the SDK and standalone Express kit',async t=>{
  const {config,events,attempts}=await sink(t);
  const express=load('express5'), app=express();
  const kit=load('./apiImpact.js');
  const saved={...process.env};
  t.after(()=>{process.env=saved;});
  Object.assign(process.env,{API_IMPACT_SERVICE_ID:config.serviceId,API_IMPACT_INGEST_TOKEN:config.ingestToken,
    API_IMPACT_IDENTITY_KEY:'private-test-identity-key'});
  let reads=0;
  const fields={method:'POST',path:'/orders',requestFields:['/carrier'],responseFields:['/tracking_code']};
  const agent=monitor(app,{...config,consumerId:()=>{reads++;return 'trusted';},fields});
  app.use(express.json());
  const runtime=kit.observeRuntime({...config,...fields});
  app.post('/orders',runtime,kit.observeInteractionJson({...config,...fields,accountId:()=> 'trusted'}),
    (req,res)=>res.json({tracking_code:'private-reply'}));
  const host=await server(t,app);
  for(let i=0;i<10;i++)assert.equal((await fetch(host+'/orders',{method:'POST',
    headers:{'Content-Type':'application/json'},body:'{"carrier":"private-carrier"}'})).status,200);
  await runtime.close();await agent.close();
  assert.equal(reads,10);
  assert.equal(events.length,20);
  assert.equal(events.filter(e=>e.kind==='interaction_seen'&&e.request_fields[0].path==='/carrier'&&
    e.response_fields[0].path==='/tracking_code').length,10);
  assert.equal(events.filter(e=>e.duration_ms!==undefined).length,10);
  assert.ok(events.every(e=>e.consumer_id==='trusted'));
  assert.doesNotMatch(attempts.join(''),/private-reply|private-carrier/);
});

test('honor a long Retry-After without sending subsequent batches early', async t=>{
  let hits=0;
  const impactUrl=await server(t,(req,res)=>{
    hits++;
    req.resume();
    res.writeHead(429,{'Retry-After':'90'}).end();
  });
  const express=load('express5'),app=express();
  const config={impactUrl,serviceId:'orders',ingestToken:'private-test-credential'};
  assert.throws(()=>monitor(app,{...config,flushIntervalMs:0}));
  const agent=monitor(app,{...config,flushIntervalMs:60000});
  app.get('/orders',(req,res)=>res.json({}));
  const host=await server(t,app);
  for(let i=0;i<2;i++){
    await fetch(host+'/orders');
    await agent.flush();
  }
  assert.equal(hits,1);
  assert.ok(agent.stats().retryAt>Date.now());
  assert.equal(agent.stats().dropped,2);
  await agent.close();
});
