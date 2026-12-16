// No server, document corpus, credentials or provider calls.
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const script = fs.readFileSync('pipeline/ui.html','utf8').split('<script>').at(-1).split('</script>')[0];
const ui = script.slice(0,script.lastIndexOf('(async () => {'));
const response = data => ({ok:true, json:async()=>data});
const passage = text => response({type:'passage',text});
const denied = {ok:false,status:409,json:async()=>({error:'<private diagnostic>'})};
function deferred() {
  let resolve;
  const promise = new Promise(r=>{resolve=r;});
  return {promise,resolve};
}
function harness(fetch) {
  const nodes = new Map(), urls = new Set();
  function el(key) {
    if (!nodes.has(key)) nodes.set(key,{
      innerHTML:'',dataset:{},style:{},classList:{add(){},remove(){}},
      querySelectorAll(){return [];},addEventListener(){},
      setAttribute(name,v){this[name]=v;}
    });
    return nodes.get(key);
  }
  const ctx = vm.createContext({
    fetch,console,AbortController,URLSearchParams,location:{search:''},
    URL:{createObjectURL(){const url='blob:page-'+urls.size;urls.add(url);return url;},
      revokeObjectURL(url){urls.delete(url);}},
    document:{querySelector:el,querySelectorAll:()=>[],addEventListener(){}},
    localStorage:{removeItem(){}},sessionStorage:{getItem:()=>'s'},window:{addEventListener(){}}
  });
  const run = code=>vm.runInContext(code,ctx,{timeout:3000});
  run(ui);
  const open = ids=>{
    const button=el(ids);
    button.dataset={ids,case:'c',document:'d',rid:'turn'};
    ctx.button=button;
    return run('openSource(button)');
  };
  return {run,open,ctx,el,urls,pane:el('#page')};
}
test('failure clears the previous evidence immediately and reports the failure', async()=>{
  const req=deferred();
  const {open,pane}=harness(url=>url.includes('id=a')?passage('OLD EVIDENCE'):req.promise);
  await open('a');
  assert.match(pane.innerHTML,/OLD EVIDENCE/);
  const pending=open('b');
  const loading=pane.innerHTML;
  req.resolve(denied);
  await pending;
  assert.doesNotMatch(loading,/OLD EVIDENCE/);
  assert.match(loading,/Loading/i);
  assert.match(pane.innerHTML,/role="alert"/);
  assert.doesNotMatch(pane.innerHTML,/OLD EVIDENCE|private diagnostic/);
});
for (const late of ['success','failure']) {
  test('stale '+late+' cannot overwrite the newer selection even if abort is ignored',async()=>{
    const req=deferred();
    const {open,pane}=harness(url=>url.includes('id=a')?req.promise:passage('SECOND CLICK'));
    const first=open('a');
    await open('b');
    req.resolve(late==='success'?passage('FIRST CLICK'):denied);
    await first;
    assert.match(pane.innerHTML,/SECOND CLICK/);
    assert.doesNotMatch(pane.innerHTML,/FIRST CLICK|role="alert"/);
  });
}
test('late page bytes cannot replace a later error or leak a preview URL',async()=>{
  const image=deferred(),started=deferred();
  const {open,pane,urls}=harness(url=>{
    if(url.startsWith('/page/'))return {ok:true,blob:()=>{started.resolve();return image.promise;}};
    return url.includes('id=a')?response({type:'passage',text:'OLD',page:3}):denied;
  });
  const first=open('a');await started.promise;
  await open('b');image.resolve(new Blob());await first;
  assert.match(pane.innerHTML,/role="alert"/);
  assert.doesNotMatch(pane.innerHTML,/OLD|<img/);
  assert.equal(urls.size,0);
});
test('a failed later page discards the whole preview and releases earlier images',async()=>{
  const {open,pane,urls}=harness(url=>url.startsWith('/page/2')?denied:
    url.startsWith('/page/1')?{ok:true,blob:async()=>new Blob()}:
      response({type:'passage',text:'INCOMPLETE',pages:[1,2]}));
  await open('a');
  assert.match(pane.innerHTML,/role="alert"/);
  assert.doesNotMatch(pane.innerHTML,/INCOMPLETE|<img/);
  assert.equal(urls.size,0);
});
test('unknown source is visible and no part of a grouped selection is shown',async()=>{
  const {open,pane}=harness(url=>url.includes('id=b')?response({type:'unknown'}):passage('PARTIAL'));
  await open('a,b');
  assert.match(pane.innerHTML,/role="alert"/);
  assert.doesNotMatch(pane.innerHTML,/PARTIAL/);
});
test('resetting the viewer invalidates pending evidence',async()=>{
  const req=deferred();
  const {open,pane,run}=harness(()=>req.promise);
  const pending=open('a');run('emptyPage()');
  const cleared=pane.innerHTML;
  req.resolve(passage('OLD THREAD'));await pending;
  assert.equal(pane.innerHTML,cleared);
});
test('corrupt page pixels give an error, and a superseded decoder cannot clear new evidence',async()=>{
  const {open,pane,urls}=harness(url=>url.startsWith('/page/')?{ok:true,blob:async()=>new Blob()}:
    url.includes('id=a')?response({type:'passage',text:'SCAN',page:6}):passage('NEW'));
  const img={src:'blob:page-0',complete:false};
  pane.querySelectorAll=()=>pane.innerHTML.includes('<img')?[img]:[];
  await open('a');
  const delayed=img.onerror;
  await open('b');delayed();
  assert.match(pane.innerHTML,/NEW/);
  assert.equal(urls.size,0);
  await open('a');img.onerror();
  assert.match(pane.innerHTML,/role="alert"/);
  assert.doesNotMatch(pane.innerHTML,/SCAN/);
  assert.equal(urls.size,0);
});
test('dashboard distinguishes unlike checks and retains document, scan and loss evidence',async()=>{
  const row={document_id:'d',stage:'reader',item_kind:'blocks',n_in:200,n_out:190,n_held:8,n_dropped:2,red:false,items:[]};
  const data={case_id:'example',red:1,rows:[row,{...row,stage:'storage',item_kind:'rows',n_in:20,n_out:19,
    n_held:0,n_dropped:0,red:true,items:[{item_id:'c1',source_id:'s1',outcome:'unexplained',reason:'<missing>'}]}],
    document_outcomes:[{name:'doc.pdf',status:'ready',pages:6},{name:'<unsafe>',status:'not_read',reason:'<unsupported>'},
      {name:'scan',status:'held',pages_awaiting_ocr:[3,5]}],
    scan_results:[{file:'<unsafe>',verdict:'Alert',clean:false,reason:'Scanner warning'}]};
  const {el,run}=harness(()=>response(data));
  await run('loadProof()');
  const h=el('#proofcol').innerHTML;
  for(const s of ['Admin dashboard','1 of 3 listed items ready','&lt;unsupported&gt;','Awaiting OCR on pages 3, 5',
    'Scanner warning','Mismatch · storage','&lt;missing&gt;','data-ids="s1"','<b>190</b> out','<b>8</b> held','<b>2</b> dropped'])
    assert.ok(h.includes(s),s);
  assert.doesNotMatch(h,/<unsafe>|<unsupported>|<missing>|id="loss-test"/);
  for(const [name,n] of [['Checks recorded',2],['With holds',1],['With drops',1],['Unexplained mismatches',1]])
    assert.ok(h.includes('class="metric-label">'+name+'</span><b>'+n+'</b>'));
  for(const key of ['all','held','dropped','danger'])assert.ok(h.includes('data-check-filter="'+key+'"'));
});
test('filtering preserves overlapping holds and drops and restores clean groups',()=>{
  const {ctx,run,el}=harness();
  const row=(bad,flag)=>({classList:{contains:()=>bad},dataset:{held:String(flag),dropped:String(flag)}});
  const groups=[row(true,false),row(false,true),row(false,false)].map(r=>({querySelectorAll:()=>[r]}));
  ctx.document.querySelectorAll=()=>groups;
  for(const [key,expected] of [['danger',[false,true,true]],['held',[true,false,true]],['dropped',[true,false,true]],['all',[false,false,false]]]){
    el('#check-filter').value=key;run('filterChecks()');
    assert.deepEqual(groups.map(g=>g.hidden),expected);
    assert.deepEqual(groups.map(g=>g.querySelectorAll()[0].hidden),expected);
  }
});
test('reference tree keeps real gaps, nested holds, other parents, and links through calculations',()=>{
  const {run,ctx}=harness();
  ctx.rec={status:'PARTIAL',steps_log:[],facts:{F1:{source:{source_id:'c/d::a',document_id:'d'}}},
    derived:{D1:{inputs:{a:'F1'}}},final:[{text:'Total',ids:['D1']}],
    branches:[{ref_id:'a',document:'d',printed:'Note 10',status:'resolved',pages:[4,5,7,8],evidence_ids:['c/d::a']},
      {ref_id:'b',document:'d',printed:'<footer>',parent:'a',parents:['a','c'],status:'unresolved',reason:'<gap>',
       unavailable:[6],budget_omitted:[9,10],from_source_id:'c/d::a'},
      {ref_id:'c',printed:'Other origin',status:'resolved',pages:[1]}]};
  const h=run("auditedAnswer(rec,'q')").split('<h3>References</h3>')[1];
  for(const text of ['2 resolved · 1 unresolved','Next unresolved','Hop 1 · d · PDF 4–5, 7–8','ref-children',
    'Hop 2','Unavailable pages · 6','Outside page budget · 9–10','&lt;gap&gt;','&lt;footer&gt;',
    'href="#q-F1"','href="#q-D1"','href="#q-line-0"','href="#q-ref-2"'])assert.ok(h.includes(text),text);
  assert.doesNotMatch(h,/4–8|<footer>|<gap>/);
  assert.equal((h.match(/class="ref-node"/g)||[]).length,3);
});
test('orphaned and circular paths remain visible once, without being called resolved',()=>{
  const {run,ctx}=harness();
  ctx.rec={steps_log:[],facts:{},final:[],branches:[
    {ref_id:'1',parent:'missing',printed:'ORPHAN',status:'unresolved'},
    {ref_id:'2',parent:'3',printed:'FIRST',status:'open'},
    {ref_id:'3',parent:'2',printed:'SECOND',status:'unresolved'}]};
  const h=run("auditedAnswer(rec,'q')");
  assert.match(h,/0 resolved · 2 unresolved · 1 other/);
  assert.match(h,/missing or circular/);
  for(const word of ['ORPHAN','FIRST','SECOND'])assert.ok(h.includes(word));
  assert.equal((h.match(/class="ref-node"/g)||[]).length,3);
});
test('next unresolved expands ancestor paths, focuses the target and wraps',()=>{
  const {ctx,run}=harness();
  const visits=[];
  const parent={tagName:'DETAILS',open:false};
  const nodes=[0,1].map(i=>({tagName:'DETAILS',parentElement:parent,scrollIntoView(){},
    querySelector:()=>({focus(){visits.push(i);}})}));
  ctx.button={dataset:{},closest:()=>({querySelectorAll:()=>nodes})};
  for(let i=0;i<3;i++)run('nextUnresolved(button)');
  assert.ok(parent.open && nodes.every(n=>n.open));
  assert.deepEqual(visits,[0,1,0]);
});
