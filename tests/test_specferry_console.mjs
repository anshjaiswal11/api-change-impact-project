import test from 'node:test';
import assert from 'node:assert/strict';
import {example, sampleNames} from '../impact/console/preview.js';
import {flow, grouped, stats, plot} from '../impact/console/visuals.js';
import {tree} from '../impact/console/reviews.js';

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
