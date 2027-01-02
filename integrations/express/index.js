'use strict';
const { AsyncLocalStorage } = require('node:async_hooks');
const { randomUUID, createHash } = require('node:crypto');
const { channel } = require('node:diagnostics_channel');
const legacy = require('./apiImpact.js');
const { sendBatch, pseudonymousAccount, waitUntil, register, compile, fieldMatches } = legacy.internal;
const { localReview } = require('./review.js');

const installed = new WeakMap();
const methods = new Set(['GET','HEAD','PUT','POST','PATCH','DELETE','OPTIONS','TRACE']);
const validId = /^[A-Za-z0-9_-]{1,64}$/;
const hidden = '/__unmatched__';
const unknown = '/__unsupported__';
const safe = (fn, fallback) => { try { return fn(); } catch { return fallback; } };
const elapsed = start => Math.min(86400000, Math.max(0, Math.round((performance.now()-start)*1000)/1000));

function origin(value) {
  const url = new URL(value);
  const loopback = ['localhost','127.0.0.1','[::1]'].includes(url.hostname);
  if (!(url.protocol === 'https:' || (loopback && url.protocol === 'http:')) ||
      url.username || url.password || url.pathname !== '/' || url.hash || url.search) {
    throw new Error('SpecFerry needs an HTTPS origin without credentials, paths or queries.');
  }
  return url.origin;
}

// Only framework-declared patterns enter this function. Never pass a resolved URL or baseUrl.
function template(path) {
  if (typeof path !== 'string' || !path.startsWith('/') || path.length > 512) return null;
  const result = path.replace(/:([A-Za-z_][A-Za-z0-9_]*)/g, '{$1}');
  if (!/^\/(?:[a-zA-Z0-9_./~-]|\{[a-zA-Z_][a-zA-Z0-9_]*\})*$/.test(result)) return null;
  return result.length<=512 ? result : null;
}

function queueFor(host, service, token, capacity, schedule, flushIntervalMs) {
  const counts = { queued:0, delivered:0, dropped:0, pending:0, unsupported:0, identityErrors:0, captureErrors:0 };
  const queues = new Map();
  let active, wake;
  counts.retryAt=0;
  counts.duplicateRegistrations=0;
  // Keep normal traffic off the request path. Flush early on capacity and explicit shutdown.
  function scheduleDrain() {
    active = new Promise(resolve=>{
      const timer=setTimeout(resolve,flushIntervalMs);
      wake=()=>{clearTimeout(timer);resolve();};
    }).then(drain);
    try { schedule(active); } catch { counts.captureErrors++; }
  }
  async function drain() {
    while (counts.pending) {
      for (const [path,list] of queues) {
        if (!list.length) continue;
        const batch=list.splice(0,100);
        const events=batch[0].counts ? mergeBuckets(batch) : batch;
        const ok = Date.now()>=counts.retryAt && await sendBatch(host + path.replace('{service}', service),
          token, JSON.stringify({events}), until=>{counts.retryAt=until;});
        counts.pending -= batch.length;
        counts[ok ? 'delivered' : 'dropped'] += batch.length;
      }
    }
    active = undefined;
  }
  function push(path,event) {
    if (counts.pending >= capacity) { counts.dropped++; return; }
    counts.queued++; counts.pending++;
    if (!queues.has(path)) queues.set(path,[]);
    queues.get(path).push(event);
    if (!active) scheduleDrain();
    if (queues.get(path).length>=100 || counts.pending>=capacity) wake();
  }
  return { counts, push, flush:async()=>{while (active) {wake();await active;}} };
}

function mergeBuckets(batch) {
  const grouped=new Map();
  for (const event of batch) {
    const key=JSON.stringify([event.bundle_id,event.minute,event.consumer_id]);
    if (!grouped.has(key)) {grouped.set(key,event);continue;}
    const target=grouped.get(key).counts;
    for (const [k,v] of Object.entries(event.counts)) {
      if (k==='by_rule') {
        target.by_rule??={};
        for (const [id,n] of Object.entries(v)) target.by_rule[id]=(target.by_rule[id]??0)+n;
      } else target[k]=(target[k]??0)+v;
    }
  }
  return [...grouped.values()];
}

function classify(err, state) {
  if (!state || state.done || !err) return;
  const name = safe(()=>err.name);
  state.exception = ['TypeError','RangeError','ReferenceError','SyntaxError'].includes(name) ? name : 'Error';
  // Hash source locations locally. Do not export stack, file names, messages or error properties.
  const stack = safe(()=>err.stack);
  const frames = typeof stack==='string' ? stack.slice(0,8192).split('\n').slice(1)
    .filter(s=>/^\s+at /.test(s)).slice(0,4).map(s=>s.split(/[\\/]/).pop()) : [];
  state.fingerprint = createHash('sha256').update([state.exception,...frames].join('\n')).digest('hex');
}

function dependencies(context, aliases) {
  if (!aliases.size) return ()=>{};
  const inflight = new WeakMap();
  function start(req, destination) {
    const state = context.getStore();
    if (!state || state.done) return;
    const alias = aliases.get(destination);
    if (!alias) return;
    if (state.calls.length + state.open >= 8) { state.omitted++; return; }
    state.open++;
    inflight.set(req,{state,alias,at:performance.now()});
  }
  function finish(req,status,error) {
    const record = inflight.get(req);
    if (!record) return;
    inflight.delete(req);
    const { state,alias,at } = record;
    if (state.done) return;
    state.open--;
    if (Number.isInteger(status) && status>=100 && status<=599)
      state.calls.push({alias,duration_ms:elapsed(at),status_code:status});
    else state.calls.push({alias,duration_ms:elapsed(at),
      error:/TIMEOUT|TIMEDOUT/.test(error?.code || '')?'timeout':'connection'});
  }
  const hooks = [];
  function on(name,fn) {
    const ch=channel(name);
    // Exceptions in diagnostics_channel subscribers could otherwise affect the application.
    const listener=data=>{safe(()=>fn(data));};
    ch.subscribe(listener);
    hooks.push(()=>ch.unsubscribe(listener));
  }
  on('undici:request:create',({request})=>start(request,String(request.origin)));
  on('undici:request:headers',({request,response})=>finish(request,response.statusCode));
  on('undici:request:error',({request,error})=>finish(request,null,error));
  on('http.client.request.start',({request})=>{
    const host=request.getHeader('host');
    if (!host || !request.protocol) return;
    start(request,new URL(request.protocol+'//'+host).origin);
    if (!inflight.has(request)) return;
    request.once('response',res=>finish(request,res.statusCode));
    request.once('close',()=>finish(request));
  });
  return ()=>hooks.forEach(fn=>fn());
}

function monitor(app, options={}) {
  if (!app || installed.has(app)) throw new Error('Install one SpecFerry collector per app.');
  const framework = typeof app.addHook==='function'?'fastify':typeof app.use==='function'?'express':
    typeof app.prependListener==='function'?'node':null;
  const service = options.serviceId ?? process.env.API_IMPACT_SERVICE_ID;
  const token = options.ingestToken ?? process.env.API_IMPACT_INGEST_TOKEN;
  const host = origin(options.impactUrl ?? process.env.API_IMPACT_URL);
  const environment = options.environment ?? process.env.API_IMPACT_ENVIRONMENT ?? 'production';
  const apiVersion = options.apiVersion ?? process.env.API_IMPACT_VERSION;
  const identityKey = options.identityKey ?? process.env.API_IMPACT_IDENTITY_KEY;
  const flushIntervalMs=options.flushIntervalMs??1000;
  const capacity = options.maxPending ?? 2048, rate = options.sampleRate ?? 1;
  if (!framework || typeof token!=='string' || !/^[!-~]{16,4096}$/.test(token) ||
      typeof service!=='string' || !validId.test(service) || typeof environment!=='string' ||
      !/^[a-z][a-z0-9_-]{0,31}$/.test(environment) || environment==='legacy' ||
      (apiVersion!==undefined && (typeof apiVersion!=='string'||!/^[A-Za-z0-9_.+-]{1,80}$/.test(apiVersion))) ||
      !Number.isInteger(flushIntervalMs) || flushIntervalMs<100 || flushIntervalMs>120000 ||
      !Number.isInteger(capacity) || capacity<1 || capacity>100000 ||
      !Number.isFinite(rate) || rate<0 || rate>1 ||
      (options.accountId && (typeof options.accountId!=='function'||typeof identityKey!=='string'||identityKey.length<16)) ||
      (options.consumerId && typeof options.consumerId!=='function') || (options.accountId && options.consumerId) ||
      (options.waitUntil && typeof options.waitUntil!=='function')) throw new Error('Invalid SpecFerry collector configuration.');
  const aliases = new Map();
  for (const [name,url] of Object.entries(options.dependencies??{})) {
    const target = origin(url);
    if (!validId.test(name) || target===host || aliases.has(target) || aliases.size>=32)
      throw new Error('Specify up to 32 unique external origins with opaque aliases.');
    aliases.set(target,name);
  }
  const fields = options.fields;
  if (fields && (framework!=='express' || !(options.accountId || options.consumerId) ||
      !methods.has(fields.method) || !fields.path?.startsWith('/') || template(fields.path)!==fields.path ||
      (fields.requestFields===undefined && fields.responseFields===undefined) ||
      !Number.isInteger(fields.status??200) || (fields.status??200)<200 || (fields.status??200)>299))
    throw new Error('Choose an Express JSON operation, approved pointers and trusted identity.');
  const requestRules=compile(fields?.requestFields), responseRules=compile(fields?.responseFields);
  const rules = options.review && localReview(options.review,service,environment);
  const queue = queueFor(host,service,token,capacity,options.waitUntil??waitUntil,flushIntervalMs);
  const context = new AsyncLocalStorage(), states = new WeakMap();
  let closed=false, restore=()=>{}, unsubscribe=()=>{};
  function consumer(req) {
    try {
      const id=options.accountId?pseudonymousAccount(req,options.accountId,true,identityKey):options.consumerId?.(req);
      if (id==null) return;
      if (typeof id==='string' && validId.test(id)) return id;
    } catch { /* Invalid resolver must not prevent anonymous monitoring. */ }
    queue.counts.identityErrors++;
  }
  function route(req,s) {
    if (framework==='node') return options.routeTemplate?.(req);
    if (framework==='fastify') return req.routeOptions?.url;
    if (!req.route) return;
    const base=req.baseUrl||'';
    const prefix=s.mounts.get(base);
    if (base && !prefix) return false;
    if (typeof req.route.path!=='string') return false;
    return (prefix||'')+req.route.path;
  }
  function complete(req,res,error) {
    const s=states.get(req);
    if (!s || s.done) return;
    s.done=true;
    if (closed) { queue.counts.dropped++; return; }
    try {
      const status=error && !res.headersSent ? null : res.statusCode;
      if (status!==null && (!Number.isInteger(status)||status<100||status>599)) {queue.counts.dropped++;return;}
      const pattern=safe(()=>route(req,s),false);
      const path=template(pattern);
      const source=path?'template':pattern==null?'unmatched':'unsupported';
      if (!path) queue.counts.unsupported++;
      const id=consumer(req);
      const diagnostics={framework, route_source:source, exception:s.exception, fingerprint:s.fingerprint,
        tracking:aliases.size>0, dependencies:s.calls, omitted_calls:Math.min(65535,s.omitted+s.open)};
      if (s.sampled) queue.push('/v1/services/{service}/telemetry',{
        event_id:randomUUID(),environment,method:s.method,path_template:path||(pattern==null?hidden:unknown),
        api_version:apiVersion,consumer_id:id,status_code:status,observed_at:new Date().toISOString(),
        duration_ms:elapsed(s.start),sample_rate:rate,error,diagnostics,
      });
      if (s.fields && id && !error && status===(fields.status??200) && path===fields.path)
        queue.push('/v2/services/{service}/evidence',{
          event_id:randomUUID(),kind:'interaction_seen',observed_at:new Date().toISOString(),
          environment,method:s.method,path_template:path,status_code:status,consumer_id:id,
          identity_kind:options.accountId?'pseudonymous':'application_account',source:'express',...s.fields
        });
      if (rules && !error && status>=200 && status<300 && path)
        rules(req,s.method,path,id,queue.push);
    } catch { queue.counts.captureErrors++; }
  }
  function begin(req,res,next) {
    const method=req.method;
    if (closed || !methods.has(method) || states.has(req)) return next();
    const ownsRuntime=register(req,service,environment,'runtime');
    if (!ownsRuntime) queue.counts.duplicateRegistrations++;
    const sampled=ownsRuntime && Math.random()<rate;
    if (!sampled && !rules && !fields) return next();
    const s={start:performance.now(),method,sampled,done:false,mounts:new Map(),calls:[],omitted:0,open:0};
    states.set(req,s);
    if (fields && fields.method===method && typeof res.json==='function' &&
        register(req,service,environment,'fields:'+method+':'+fields.path+':'+(fields.status??200))){
      const original=res.json;
      res.json=function(body){
        try {
          if (res.statusCode===(fields.status??200) && template(route(req,s))===fields.path && !s.fields){
            const json=req.get('content-type')?.split(';')[0].trim().toLowerCase()==='application/json';
            const plain=(req.get('content-encoding')||'identity').toLowerCase()==='identity';
            const sent=json && plain?fieldMatches(req.body,requestRules):null;
            const received=fieldMatches(body,responseRules);
            if (sent!==null || received!==null) s.fields={request_fields:sent,response_fields:received};
          }
        }catch{queue.counts.captureErrors++;}
        return original.apply(this,arguments);
      };
    }
    res.once('finish',()=>complete(req,res));
    res.once('close',()=>complete(req,res,'connection'));
    if (aliases.size) return context.run(s,next);
    return next();
  }
  function request(req,res){begin(req,res,()=>{});}
  if (framework==='express') {
    app.use(begin);
    // Track declared mount prefixes. A resolved baseUrl is only a local lookup key.
    const use=app.use;
    function mounted(path,...handlers) {
      if (typeof path!=='string' || !handlers.length) return use.apply(this,arguments);
      const prefix=template(path);
      function remember(req,res,next){
        const s=states.get(req);
        if (s && prefix && s.mounts.size<32) s.mounts.set(req.baseUrl,prefix.replace(/\/$/,''));
        next();
      }
      return use.call(this,path,remember,...handlers);
    }
    app.use=mounted;
    restore=()=>{if(app.use===mounted)app.use=use;};
  } else if (framework==='fastify') {
    app.addHook('onRequest',(req,reply,next)=>begin(req,reply.raw,next));
    app.addHook('onError',(req,reply,err,next)=>{safe(()=>classify(err,states.get(req)));next();});
    app.addHook('onTimeout',(req,reply,next)=>{complete(req,reply.raw,'timeout');next();});
  } else {
    if (aliases.size) throw new Error('Dependency tracking requires Express or Fastify.');
    app.prependListener('request',request);
    restore=()=>app.removeListener('request',request);
  }
  unsubscribe=dependencies(context,aliases);
  const controller={
    errors(err,req,res,next){safe(()=>classify(err,states.get(req)));next(err);},
    captureException(req,err){safe(()=>classify(err,states.get(req)));},
    stats:()=>({...queue.counts}),
    flush:queue.flush,
    async close(){
      if(!closed){closed=true;restore();unsubscribe();installed.delete(app);}
      await queue.flush();
    }
  };
  installed.set(app,controller);
  return controller;
}

module.exports.monitor = monitor;
module.exports.observeInteractionJson = legacy.observeInteractionJson;
