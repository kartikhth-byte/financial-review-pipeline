/* No browser side effects. Exercise HTML rendering functions with synthetic data. */
'use strict';
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const root=process.cwd();
const script=fs.readFileSync(root+'/pipeline/ui.html','utf8').split('<script>').at(-1).split('</script>')[0];
new vm.Script(script);
const fields=new Map(),el=k=>{if(!fields.has(k))fields.set(k,{style:{},dataset:{},classList:{add(){},remove(){},toggle(){}},addEventListener(){}});return fields.get(k)};
const ctx=vm.createContext({URL,console,URLSearchParams,location:{search:''},document:{querySelector:el,addEventListener(){},querySelectorAll(){return []}},localStorage:{removeItem(){}},sessionStorage:{getItem(){return 'tmp'},setItem(){}},window:{addEventListener(){}}});
vm.runInContext(script.slice(0,script.lastIndexOf('(async () => {')),ctx,{timeout:3000});
const rec=JSON.parse(fs.readFileSync(0,'utf8'));
const untrusted='<not-an-html-element data-title="bad">';
rec.question=untrusted;
rec.facts.F1.source.file=untrusted;
ctx.rec=rec;
const result=vm.runInContext("auditedAnswer(rec,'review-42')",ctx,{timeout:3000});
const sections=['Facts used','Pages used','What the system worked out','Final answer','Show working','References'];
for(const s of sections)assert(result.includes(s),s);
assert(!result.includes(untrusted));
assert(result.includes('&lt;not-an-html-element'));
assert(result.includes('data-export="json"')&&result.includes('data-export="pdf"'));
assert(result.includes('href="#review-42-F1"')&&result.includes('href="#review-42-F2"'));
const finals=result.split('Final answer').at(-1).split('Search totals')[0],trace=result.split('Show working').at(-1).split('References')[0];
const proof={case_id:'test',red:1,rows:[{document_id:'test-doc',stage:'chunking',item_kind:'items',red:true,n_in:3,n_out:2,n_held:0,n_dropped:0,counted_from:'source',items:[{item_id:'C1',source_id:'source1',outcome:'unexplained',reason:untrusted}]}],answers:[],mime_parts:[],conversation:{}};
const extras=['HELD','PARTIAL','CLARIFY'].map(status=>({...rec,status,final:status==='PARTIAL'?rec.final:[]}));
for(const extra of extras){
 ctx.extra=extra;
 const html=vm.runInContext("auditedAnswer(extra,'additional')",ctx,{timeout:3000});
 assert(html.includes(extra.status));
 assert.strictEqual((html.match(/<li>/g)||[]).length,extra.steps_log.length);
 assert(html.includes('data-export="json"')&&html.includes('data-export="pdf"'));
 if(['HELD','CLARIFY'].includes(extra.status))assert(!extra.final.length);
}
console.log('All three additional HELD, PARTIAL and CLARIFY scenarios rendered with every step.');
ctx.proof=proof;
ctx.fetch=async (path,opt)=>{
 if(path.startsWith('/api/proof/simulate?')){
  assert.strictEqual(opt.method,'POST');assert.strictEqual(opt.headers['Content-Type'],'application/json');
  let scope=new URL(path,'http://local.test').searchParams;
  assert.deepStrictEqual(scope.getAll('document_id'),['alpha','beta']);
  assert.strictEqual(scope.get('case_id'),'test');
  assert.deepStrictEqual(JSON.parse(opt.body),{case_id:'test',stage:'reader'});
  return {ok:true,json:async()=>ctx.result};
 }
 return {ok:true,json:async()=>proof};
};

(async()=>{
await vm.runInContext('ACTIVE_DOCUMENT={case_id:"test",document_ids:["alpha","beta"]}; loadProof()',ctx,{timeout:3000});
const rows=el('#proofcol').innerHTML;
assert(rows.includes('chunking')&&rows.includes('source1')&&rows.includes('unexplained'));
assert(!rows.includes(untrusted));
assert(!rows.includes('id="loss-test"'));
proof.red=0;proof.controls=['reader','page_check'];
await vm.runInContext("loadProof()",ctx);
const button=el('#loss-test'),target=el('#loss-result');el('#loss-stage').value='reader';
assert(typeof button.onclick==='function');
for(const [outcome,text] of [['detected','Simulated mismatch detected'],['missed','Loss was missed'],['unavailable','No suitable item at this stage']]){
 ctx.result={outcome,stage:'reader',rows:outcome==='detected'?[{document_id:'alpha',item_kind:'cells',n_in:4,n_out:3,missing:[untrusted]}]:[]};
 await button.onclick({currentTarget:button});
 assert.strictEqual(button.disabled,false);
 assert(target.textContent.includes(text));
 if(outcome==='detected'){assert(target.textContent.includes(untrusted));assert(target.textContent.includes('4 in / 3 out'))}
 assert(!target.innerHTML);
}
const li=trace.split('<li>').slice(1).map(n=>n.split('</li>')[0]);assert.strictEqual(li.length,14);
const hasCitation=t=>/data-ids=|href="#/.test(t);
li.slice(1).forEach((n,i)=>assert(hasCitation(n),'step '+(i+2)+' lacks clickable evidence'));
console.log('Clickable trace citations '+li.filter(hasCitation).length+'/'+li.length);
const pan=el('#page');pan.querySelectorAll=()=>[];
for(const kind of ['email','passage']){
 const test='🚕 <x> Åβ revised';
 ctx.fetch=async(path,opt)=>{
  const qs=new URL(path,'https://offline.test').searchParams;
  assert.strictEqual(qs.get('case_id'),'cid'); assert.strictEqual(qs.get('document_id'),'d21');
  assert.strictEqual(qs.get('id'),'cid/d21::u1');
  return {ok:true,json:async()=>({type:kind,from:'Sender',body:test,text:test})}
 };
 ctx.btn={dataset:{case:'cid',document:'d21',ids:'cid/d21::u1',span:'[6,8]',rid:'review-42'},setAttribute(){}};
 await vm.runInContext('openSource(btn)',ctx);
 assert(pan.innerHTML.includes('<mark>Åβ</mark>')&&!pan.innerHTML.includes('<x>'),pan.innerHTML);
}
console.log('Unicode highlights in passage and email, escaping and source scope verified');
ctx.fetch=async()=>{throw new Error('interrupted')};
await button.onclick({currentTarget:button});
assert(!button.disabled && target.textContent==='interrupted');
console.log('Scope, local controls, rendering of detection, missed, unavailable and interrupted simulation passed.');
console.log('Rendered all sections, calculator links, both export buttons, red-row link and escaped text.');
console.log(JSON.stringify({recorded:rec.steps_log.length,ordered_items:(trace.match(/<li\b/g)||[]).length,final_line_classifications:['calculated','reported'].every(k=>finals.toLowerCase().includes(k)),trace_citations:/(data-ids=|href="#)/i.test(trace),loss_action:/inject|simulate|test loss|run control/i.test(rows)},null,2));
})().catch(e=>{console.error(e);process.exitCode=1});
