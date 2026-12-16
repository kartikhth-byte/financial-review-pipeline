/* Offline test of the real reference tree and its deferred source links.
   Run with "node tests/r3_evidence_ui.js" from the checkout. */
'use strict';
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const html=fs.readFileSync('pipeline/ui.html','utf8');
const script=html.split('<script>').at(-1).split('</script>')[0];
const listeners={};
const empty={addEventListener(){},classList:{add(){},remove(){}},style:{},dataset:{}};
const ctx=vm.createContext({
  URL,console,URLSearchParams,location:{search:''},document:{
    querySelector:()=>empty,querySelectorAll:()=>[],addEventListener(name,fn){listeners[name]=fn}
  },localStorage:{removeItem(){}},sessionStorage:{getItem:()=>'test',setItem(){}},
  window:{addEventListener(){}}
});
vm.runInContext(script.slice(0,script.lastIndexOf('(async () => {')),ctx,{timeout:3000});
const phrase='<do-not-inject>';
const keys=Array.from({length:220},(_,n)=>'case/report::row'+n+phrase);
ctx.rec={status:'PARTIAL',question:'Evidence?',pages_used:[],steps_log:[],facts:{},final:[],
  branches:[{ref_id:'ref1',printed:'See pages 5–84',pages:[5,6],from_source_id:'case/report::source',
    evidence_ids:keys,status:'resolved'}]};
const result=vm.runInContext("auditedAnswer(rec,'q-7')",ctx,{timeout:3000});
assert(result.includes('220 evidence sources'));
assert(!result.includes(phrase));
assert(!result.includes('data-ids="case/report::row'));
const decode=s=>s.replaceAll('&quot;','"').replaceAll('&lt;','<').replaceAll('&gt;','>').replaceAll('&amp;','&');
const directory={textContent:decode(result.match(/data-source-directory>(.*?)<\/span>/)[1])};
const slot={innerHTML:'',childElementCount:0};
const panel={open:true,matches:()=>true,dataset:{sourceIndex:result.match(/data-source-index="([^"]+)"/)[1]},
  querySelector:()=>slot,closest:()=>({querySelector:()=>directory})};
listeners.toggle({target:panel});
assert.strictEqual((slot.innerHTML.match(/class="src"/g)||[]).length,keys.length);
assert(!slot.innerHTML.includes(phrase));
assert(slot.innerHTML.includes('data-rid="q-7"'));
assert(slot.innerHTML.includes('row219&lt;do-not-inject&gt;'));
const prior=slot.innerHTML;
slot.childElementCount=220;
panel.dataset.sourceIndex='invalid';
listeners.toggle({target:panel});
assert.strictEqual(slot.innerHTML,prior);
console.log('PASS: 220 source links expand on demand, escaped and scoped to their answer.');
