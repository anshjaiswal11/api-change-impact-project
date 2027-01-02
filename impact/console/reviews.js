import {tenant,service,serviceId} from './sandbox.js';

// Inspect the supplied JSON without resolving references, rendering HTML or fetching URLs.
export function tree(root,esc){
  let left=450;
  function branch(name,node,depth){
    if(--left<0||depth>12)return '<li>…</li>';
    const key=`<code>${esc(name)}</code>`;
    if(node===null||typeof node!=='object')return `<li>${key}<span>${esc(String(node??'Empty').slice(0,150))}</span></li>`;
    const children=[];
    for(const k of Object.keys(node)){
      children.push(branch(k,node[k],depth+1));
      if(left<0)break;
    }
    return `<li><details ${depth<3?'open':''}><summary>${key}</summary><ul>${children.join('')}</ul></details></li>`;
  }
  return '<ul class="tree">'+branch('OpenAPI',root,0)+'</ul>';
}

export function reviews({call,esc,action,tag,table,card,results,details,time,showDetail,promptForm,notify}){
  let approvedRules;
  let active;
  const path=()=>tenant+'/release-reviews/'+active.business.report_id;
  const customer=c=>esc(c.account.organization_name);
  const options=rows=>rows.map(([id,text])=>`<option value="${esc(id)}">${esc(text)}</option>`).join('');
  const input=(key,label,type='text')=>`<label>${label}<input required name="${key}" type="${type}"></label>`;
  const select=(key,label,rows)=>`<label>${label}<select required name="${key}">${options(rows)}</select></label>`;
  const choices=s=>s.split(' ').map(v=>[v,v.replaceAll('_',' ')]);
  async function open(id,offset=0){
    const base=tenant+'/release-reviews/'+id;
    const [snapshot,tasks]=await Promise.all([call(base),call(base+'/tasks?offset='+offset)]);
    const {business:b,validation:v,decisions,outcomes,predicted}=snapshot;
    const r=await call(service+'/impact-reports/'+b.technical_report.report_id,'report');
    active=snapshot;
    approvedRules=null;
    const names=new Map(b.customers.map(c=>[c.account.customer_id,customer(c)]));
    const bundles=[v,...snapshot.other_validations||[]].filter(Boolean);
    const pct=n=>n==null?'No outcomes':Math.round(n*100)+'% resolved';
    const checks=(snapshot.coverage||[]).map(group=>{
      const item=bundles.find(i=>i.bundle.bundle_id===group.bundle_id);
      const counts=item.counts;
      return '<div class="pad"><b>'+esc(group.method+' '+group.path_template)+'</b> · '+esc(group.bundle_id.slice(0,8))+
        '<p>'+counts.would_fail+' of '+counts.baseline_valid+' baseline-valid requests would fail · '+counts.missing_identity+' missing identity · '+counts.dropped+' dropped</p>'+
        [group.active?'':'Expired',group.complete?'':'Partial analysis',group.interrupted?'Coverage interrupted':''].filter(Boolean).map(t=>tag(t)).join(' ')+
        details('Rule and daily breakdown',item)+'</div>'+
        table(['Partner','Evaluated','Violations','Skipped','Sampled out','Dropped','Sample'],
          Object.entries(group.accounts).map(([id,c])=>[names.get(id)||esc(id),c.evaluated,c.violations,c.skipped,c.sampled_out,c.dropped,
          c.sufficient?'Meets minimum':tag('Insufficient sample')]),'Map a consumer to see coverage.');
    }).join('');
    const rows=b.customers.map(c=>[customer(c),tag(c.exposure),tag(outcomes[c.account.customer_id]||'unresolved'),
      tag(snapshot.evidence_labels?.[c.account.customer_id]||'insufficient_sample')]);
    const steps=[
      ['Specifications',r.candidate_git_sha?'Commit linked':'Manual files'],
      ['Changed operations',new Set(r.findings.map(f=>f.change.method+' '+f.change.path_template)).size],
      ['Mapped integrations',b.customers.reduce((sum,c)=>sum+c.mappings.length,0)],
      ['Field capture',r.review_counts?.evidence_gaps? r.review_counts.evidence_gaps+' gaps':r.findings.some(f=>f.field_evidence?.captured_interactions)?'Observed':'Unknown'],
      ['Rule sets',bundles.length],['Decisions',decisions.length]];
    const taskRows=tasks.items.map(t=>[esc(t.consumer_id),esc(t.action.replaceAll('_',' ')),esc(t.owner),esc(t.due_date),
      tag(t.published_at?'Published':t.approved_at?'Approved':'Draft'),action('Review','review:task',t.task_id)]);
    const eligible=b.breaking_findings.length&&b.customers.some(c=>c.mappings.length);
    const nav=(offset?action('Previous','review:offset',offset-50):'')+(tasks.next_offset!=null?action('Next','review:offset',tasks.next_offset):'');
    showDetail(card('Release review',`<div class="pad">${tag(b.environment)} · ${time(b.calculated_at)} · ${pct(snapshot.resolved_fraction)} · ${predicted.length} flagged · ${snapshot.confirmed_misses.length} confirmed misses</div>`+
      table(steps.map(([k])=>k),[steps.map(([,v])=>esc(v))])+
      table(['Customer','Evidence','Outcome','Validation'],rows,'No mapped accounts in this snapshot. Missing evidence cannot establish safety.'),
      rows.length?action('Record decision','review:decide'):'')+
      card('Shadow validation',`<div class="pad"><p>Minimum per integration · 20 identified checks spanning 15 minutes, full sampling and activity within 10 minutes. Passing checks cannot clear a dependency. Rule sets may overlap. Read each separately.</p>
      ${!r.candidate_git_sha?'<p>Manual files have no verified commit. Connect GitHub and review the pull request to bind validation to a candidate SHA.</p>'+action('Connect GitHub','page','Connect'):
        '<p>Candidate · '+esc(r.candidate_git_sha.slice(0,12))+'</p>'+(snapshot.supported_rule_ids?.length?'':'<p>No supported request constraints. Ask for a client test for response dependencies.</p>')}
      ${checks?'':'<p>No measurements saved. Deploy approved rules to the collector and reassess.</p>'}</div>`+checks,
        r.candidate_git_sha&&snapshot.supported_rule_ids?.length?action('Review rules','review:rules'):'')+
      card('Migration tasks',table(['Consumer','Action','Owner','Due date','Notice',''],taskRows,'No tasks assigned for this review.')+
        (nav?'<div class="pad">'+nav+'</div>':'')+'<div id="taskDetail"></div>',eligible?action('Assign task','review:assign'):'')+
      card('Decision history',table(['Recorded','Account','Owner','Decision','Evidence'],decisions.map(d=>[time(d.recorded_at),esc(d.customer_id),esc(d.owner),tag(d.decision),esc(d.evidence_reference)]),'No decisions recorded.')+'<div id="rollout"></div>',action('Check rollout','review:rollout'))+
      results(r,b));
  }
  function focus(id,html){
    const box=document.getElementById(id);
    box.innerHTML='<div class="pad stack">'+html+'</div>';
    box.scrollIntoView({block:'nearest'});
  }
  function form(label,fields,button,save){
    promptForm(label,fields,button,async data=>{
      await save(data);
      return ['History','Saved.'];
    },true);
  }
  let notice;
  async function command(cmd,id){
    if(cmd==='open')return open(id);
    const b=active.business;
    const changes=b.breaking_findings.map(({change:c})=>[c.change_id,[c.method,c.path_template,c.field_path,c.change_type].join(' ')]);
    if(cmd==='offset')return open(b.report_id,Number(id));
    if(cmd==='assign')return form('Assign a migration task',
      select('consumer_id','Consumer',b.customers.flatMap(c=>c.mappings.map(m=>[m.consumer_id,c.account.organization_name+' · '+m.consumer_id])))+
      select('change_id','Change',changes)+select('action','Action',choices('test_candidate update_client confirm_usage verify_replacement'))+
      input('owner','Owner ID')+input('due_date','Due date','date')+'<label>Migration ID (optional)<input name="migration_id"></label>',
      'Assign task',async data=>{
        if(!data.migration_id)delete data.migration_id;
        await call(path()+'/tasks','admin',data);
        await open(b.report_id);
      });
    if(cmd==='decide')return form('Record decision',
      select('customer_id','Customer',b.customers.map(c=>[c.account.customer_id,c.account.organization_name]))+
      select('decision','Decision',choices('review_required accepted deferred dismissed support_report confirmed_failure mitigated_before_release unaffected_with_evidence reviewed_false_alarm unresolved'))+
      input('owner','Owner ID')+input('evidence_reference','Evidence reference'), 'Save decision',async data=>{
        await call(path()+'/decisions','admin',{...data,event_id:crypto.randomUUID()});
        await open(b.report_id);
      });
    if(cmd==='task'){
      const detail=await call(tenant+'/partner-tasks/'+id);
      notice=detail;
      const t=detail.task;
      focus('taskDetail',`<b>Client test · ${esc(detail.client_verdict)}</b><p>${esc(t.message)}</p>`+
        details('Test results and migration evidence',detail)+
        (t.published_at?tag('Published to inbox','green'):t.approved_at?action('Publish to partner inbox','review:publish',id):action('Approve this notice','review:approve',id)));
    }
    if(['approve','publish'].includes(cmd)&&notice?.task.task_id===id){
      const revision=notice.task.revision;
      return form(cmd==='approve'?'Approve notice':'Publish to partner inbox',`<p>${esc(notice.task.message)}</p>`,
        cmd==='approve'?'Confirm approval':'Publish notice',async()=>{
          await call(tenant+'/partner-tasks/'+id+'/'+(cmd==='approve'?'approve':'publish?revision='+revision),'admin',
            cmd==='approve'?{revision,message_digest:notice.message_digest}:undefined,'POST');
          await open(b.report_id);
        });
    }
    if(cmd==='download'&&approvedRules){
      const link=document.createElement('a');
      link.href=URL.createObjectURL(new Blob([JSON.stringify(approvedRules)],{type:'application/json'}));
      link.download='specferry-rules.json';
      link.click();
      setTimeout(()=>URL.revokeObjectURL(link.href),5000);
      return;
    }
    if(cmd==='rules')return form('Approve one validation rule',select('change','Request constraint',changes.filter(([id])=>active.supported_rule_ids.includes(id)))+
      select('sampling','Sampling for one hour',[['0.05','5% · exploratory'],['1','100% · all eligible requests']])+
      '<p>This creates a rule set. The API owner must deploy it separately.</p>', 'Create rule set',async data=>{
        const {method,path_template}=b.breaking_findings.find(f=>f.change.change_id===data.change).change;
        const rules=await call(tenant+'/validation/rules','admin',{method,path_template,service_id:serviceId,
          report_id:b.technical_report.report_id,approved_change_ids:[data.change],sample_rate:Number(data.sampling),expires_in_minutes:60});
        approvedRules=rules;
        focus('taskDetail',`<b>Validation rules approved</b><p>Deploy this rule set to your collector for ${esc(method)} ${esc(path_template)}. It samples ${Number(data.sampling)*100}% of requests for one hour.</p>`+
          action('Download rule set','review:download')+details('Review settings',rules));
      });
    if(cmd==='rollout')return form('Check rollout',input('deployment_id','Deployment ID')+input('baseline_version','Previous API version')+
      input('method','HTTP method')+input('path_template','Route template')+input('window_minutes','Window in minutes','number')+
      '<label>Workflow name (optional)<input name="workflow" placeholder="label_created"></label>'+
      '<label>Comparison partner IDs (optional, comma separated)<input name="controls"></label><label>Reason for comparison<input name="comparison_reason"></label>',
      'Compare windows',async data=>{
        if(!data.workflow)delete data.workflow;
        data.comparison_accounts=data.controls.split(',').map(x=>x.trim()).filter(Boolean);
        delete data.controls;
        const report=await call(path()+'/rollout','admin',{...data,window_minutes:Number(data.window_minutes)});
        const rows=[...Object.entries(report.cohorts),...Object.entries(report.partners)].flatMap(([id,row])=>
          ['before','after'].map(period=>{
            const m=row[period];
            const completion=m.completion_rate==null?'—':Math.round(m.completion_rate*100)+'%';
            return [esc(id),tag(row.cohort||'group'),period,m.samples,m['400'],m['422'],
              !data.workflow?'No workflow':!m.started?'No starts':m.completed+'/'+m.started+' · '+completion,
              m.pending,m.missing,row.low_sample?'Low sample':''];
          }));
        focus('rollout','<b>Rollout comparison</b><p>'+report.caveats.map(esc).join(' ')+'</p>'+
          table(['Partner','Cohort','Window','Calls','400','422','Completed / started','Pending','Missing','Sample'],rows)+
          details('View deployment and customer groups',report));
      });
  }
  return {open,command};
}
