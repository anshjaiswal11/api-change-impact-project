'use strict';
const {randomUUID} = require('node:crypto');
const {compile} = require('./apiImpact.js').internal;

function localReview(bundle,service,environment) {
  // Evaluate a bounded projection of the application's parsed object. Never read the stream.
  const start=Date.parse(bundle.issued_at), end=Date.parse(bundle.expires_at);
  const digest=v=>typeof v==='string' && /^[a-f0-9]{64}$/.test(v);
  if (bundle.version!==1 || bundle.service_id!==service || bundle.environment!==environment ||
      !/^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/.test(bundle.bundle_id) ||
      !/^(?:[a-f0-9]{40}|[a-f0-9]{64})$/.test(bundle.revision) ||
      !digest(bundle.baseline_digest)||!digest(bundle.candidate_digest) ||
      !Number.isFinite(bundle.sample_rate) || bundle.sample_rate<=0 || bundle.sample_rate>1 ||
      !(end>start && end-start<=7*86400000) || !Array.isArray(bundle.rules) || !bundle.rules.length ||
      bundle.rules.length>16 || new Set(bundle.rules.map(r=>r.change_id)).size!==bundle.rules.length)
    throw new Error('Invalid SpecFerry review scope.');
  const rules=bundle.rules.map(r=>{
    const [{parts}]=compile([r.field]);
    const required=r.check==='required';
    const length=r.check==='maxLength';
    if (!digest(r.change_id) || parts.length>12 || parts.some(k=>!k||k.includes('*')) ||
        !['query','header','json'].includes(r.source) ||
        (r.source!=='json' && (!required || !/^\/[A-Za-z0-9_.-]{1,100}$/.test(r.field))) ||
        (required && (r.before!=null || r.after!=null)) ||
        (!required && ((!length && r.check!=='minimum') || !Number.isFinite(r.after) ||
          (r.before!=null && (!Number.isFinite(r.before)||(length?r.before<=r.after:r.before>=r.after))) ||
          (length && [r.before,r.after].some(n=>n!=null&&(!Number.isSafeInteger(n)||n<0))))))
      throw new Error('Unsupported SpecFerry review rule.');
    return {...r,parts};
  });
  const {method,path_template,bundle_id,sample_rate}=bundle;
  function evaluate(req){
    let query;
    if (rules.some(r=>r.source==='query')) {
      const raw=req.originalUrl??req.raw?.url??req.url;
      if (typeof raw!=='string'||raw.length>8192)return {unsupported:1};
      query=new URLSearchParams(raw.includes('?')?raw.slice(raw.indexOf('?')+1):'');
    }
    if (rules.some(r=>r.source==='json')) {
      const size=req.headers?.['content-length'];
      if (!req.body || typeof req.body!=='object' || Array.isArray(req.body) ||
          !/^application\/json(?:\s*;|$)/i.test(req.headers?.['content-type']??'') ||
          (req.headers?.['content-encoding']??'identity')!=='identity' ||
          !/^\d{1,6}$/.test(size) || Number(size)>65536)return {skipped_body:1};
    }
    const failed={};
    for (const rule of rules){
      const {source,change_id,parts,before,after,check}=rule;
      if (source!=='json') {
        if (!(source==='header'?Object.hasOwn(req.headers,parts[0].toLowerCase()):query.has(parts[0])))failed[change_id]=1;
        continue;
      }
      let value=req.body;
      for (let i=0;i<parts.length;i++) {
        if (!value||typeof value!=='object'||Array.isArray(value))return {unsupported:1};
        const desc=Object.getOwnPropertyDescriptor(value,parts[i]);
        if (!desc){
          if (i===parts.length-1 && check==='required')failed[change_id]=1;
          value=undefined;break;
        }
        if (!Object.hasOwn(desc,'value'))return {unsupported:1};
        value=desc.value;
      }
      if (value===undefined || check==='required')continue;
      if (check==='minimum'){
        if (!Number.isFinite(value))return {unsupported:1};
        if (before!=null && value<before)return {preexisting:1};
        if (value<after)failed[change_id]=1;
      }else{
        if (typeof value!=='string'||value.length>65536)return {unsupported:1};
        const n=Array.from(value).length;
        if (before!=null && n>before)return {preexisting:1};
        if (n>after)failed[change_id]=1;
      }
    }
    return {baseline_valid:1,would_fail:Number(Object.keys(failed).length>0),by_rule:failed};
  }
  return (req,verb,path,id,send)=>{
    const now=Date.now();
    if (verb!==method||path!==path_template||now<start||now>=end)return;
    const t=performance.now();
    let counts;
    try { counts=Math.random()>=sample_rate?{sampled_out:1}:!id?{missing_identity:1}:evaluate(req); }
    catch { counts={unsupported:1}; }
    const us=Math.ceil((performance.now()-t)*1000);
    if (us>2000)counts={dropped:1};
    counts.evaluation_us=us;
    send('/v2/services/{service}/validation-counts',{event_id:randomUUID(),bundle_id,
      minute:new Date(Math.floor(now/60000)*60000).toISOString(),consumer_id:id??null,counts});
  };
}
module.exports={localReview};
