import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';

const moduleText=await readFile(new URL('../impact/console/github.js',import.meta.url),'utf8');
const {source,github,parseContract}=await import('data:text/javascript;base64,'+Buffer.from(moduleText).toString('base64'));
const sha='a'.repeat(40);
const panel = await readFile(new URL('../impact/console/connect.js',import.meta.url),'utf8');
const helpers = panel.slice(panel.indexOf('const count='),panel.indexOf('export function connector'));
const {summary, snippet}=await import('data:text/javascript;base64,'+
  Buffer.from("const location={origin:'https://console.example'},serviceId='orders';"+helpers).toString('base64'));

test('manual review distinguishes request senders, recipients and incomplete analysis',()=>{
  const request={change:{breaking:true,schema_location:'request'},coverage:{consumers_with_field_exposure:0,
    consumers_with_confirmed_dependencies:0},field_evidence:{observed_in_request:1}};
  const preview=summary({findings:[request,request],candidate_git_sha:sha,finding_count:2,analysis_status:'partial',
    review_counts:{request_senders:1,response_recipients:0,confirmed_consumers:0,evidence_gaps:1},
    analysis_gaps:['private-path'],observed_consumers_in_window:1,report_id:'review',analyzed_at:'today'});
  assert.match(preview,/partial analysis/);
  assert.match(preview,/Changes with request senders .* 2/);
  assert.match(preview,/Distinct request senders .* 1 \/ 0 \/ 0/);
  assert.ok(!preview.includes('private-path'));
});

test('both collector settings include only approved request and response pointers',()=>{
  const route=['POST','/orders','201'];
  const fast=snippet('fastapi',route,'/tracking_code','/carrier');
  assert.ok(fast.includes('request_rules={("POST", "/orders"): ["/carrier"]}'));
  assert.ok(fast.includes('rules={("POST", "/orders", 201): ["/tracking_code"]}'));
  const express=snippet('express',route,'/tracking_code','/carrier');
  assert.ok(express.includes('responseFields: ["/tracking_code"], requestFields: ["/carrier"]'));
  assert.ok(!snippet('fastapi',route,'/tracking_code','').includes('request_rules'));
});
const spec={openapi:'3.1.0',paths:{}};
const file={type:'file',encoding:'base64',content:Buffer.from(JSON.stringify(spec)).toString('base64')};

test('validate repository and relative paths before sending GitHub requests',()=>{
  assert.throws(()=>parseContract('{}'));
  for(const repo of ['a/..','https://github.com.evil.com/a/b','org/repo/pull/0','a/b?token=x'])
    assert.throws(()=>source(repo,'api.json'));
  for(const path of ['../secret.json','api.yaml','a.json?x','docs//spec.json'])
    assert.throws(()=>source('a/b',path));
});

test('public repository loads the default branch at an immutable commit without auth',async t=>{
  const seen=[];
  t.mock.method(globalThis,'fetch',async(url,options)=>{
    assert.equal(options.headers.Authorization,undefined);
    assert.equal(options.redirect,'error');
    seen.push(url);
    return Response.json([{default_branch:'main'},{sha},file][seen.length-1]);
  });
  const result=await github(source('demo/api','schema/api.json')).read();
  assert.deepEqual(result,{sha,candidate:spec});
  assert.equal(seen[2],'https://api.github.com/repos/demo/api/contents/schema/api.json?ref='+sha);
});

test('publishing checks head, repository and open state before writing',async t=>{
  let state='open',name='team/api',head=sha;
  const comments=[];
  t.mock.method(globalThis,'fetch',async(url,options)=>{
    assert.ok(url.startsWith('https://api.github.com/repos/team/api/'));
    assert.equal(options.headers.Authorization,'Bearer tab-token');
    if(options.method==='POST') {
      assert.ok(url.endsWith('/issues/42/comments'));
      comments.push(JSON.parse(options.body).body);
      return Response.json({id:12});
    }
    return Response.json({state,head:{sha:head,repo:{full_name:name}}});
  });
  const api=github(source('https://github.com/team/api/pull/42','api.json'),'tab-token');
  assert.equal(await api.publish(sha,'preview'),12);
  name='fork/api';
  await assert.rejects(api.publish(sha,'fork'));
  name='team/api'; state='closed';
  await assert.rejects(api.publish(sha,'closed'));
  state='open'; head='b'.repeat(40);
  await assert.rejects(api.publish(sha,'stale'));
  assert.deepEqual(comments,['preview']);
});

test('GitHub completion waits for a saved connection and leaves reruns on Integrations',async t=>{
  const {connector}=await import('../impact/console/connect.js');
  const {configure}=await import('../impact/console/sandbox.js');
  configure({workspace:'test',tenant_id:'trial_'+'1'.repeat(32),service_id:'svc_'+'2'.repeat(32),demo:false});
  const form={selectedRepo:'org/api',appSpec:'openapi.json',appPull:'42',appUrl:''};
  globalThis.document={getElementById:key=>({value:form[key],checked:false})};
  globalThis.window={scrollTo(){}};
  t.after(()=>{delete globalThis.document;delete globalThis.window;});
  const actions=[];
  let fail=true;
  const live=connector({
    call:async path=>{
      if(path.endsWith('/github'))return {enabled:true,config:{repository:'org/api'}};
      assert.ok(path.endsWith('/github/connect'));
      if(fail)throw new Error('connection failed');
      return {connection:{repository:'org/api'},report:{report_id:'first'}};
    },
    completed:(repo,automatic)=>actions.push([repo,automatic]),
    load:()=>actions.push('refresh'),notify:()=>{}
  });
  await assert.rejects(live.command('enable'),/connection failed/);
  assert.deepEqual(actions,[]);
  fail=false;
  await live.command('enable');
  assert.deepEqual(actions,[['org/api',true]]);
  await live.githubStatus();
  await live.command('again');
  assert.deepEqual(actions,[['org/api',true],'refresh']);
});
