// Included only in the loopback workspace. Confirmation tokens never enter storage or URLs.
let inboxCases=[], activeMail=null, mailRevision=0, currentQuote=null, processing=false;
const money=n=>'$'+Number(n||0).toFixed(4);
function mailError(message) {
  const box=$('#mail-notice');
  box.hidden=!message; box.textContent=message||'';
}
function mailProgress(title,detail,error=false) {
  const d=$('#mail-progress');
  $('#progress-heading').textContent=title;
  $('#progress-text').textContent=detail;
  d.querySelector('progress').hidden=error;
  $('#dismiss-progress').hidden=!error;
  d.oncancel=e=>{if(!error)e.preventDefault();};
  if(!d.open)d.showModal();
}
function failMail(error) {
  processing=false;
  mailProgress('Review required',error.message||'Check the case before continuing.',true);
}
async function waitJob(start) {
  for(;;) {
    const status=await api('/api/mail/jobs/'+start.job,{document:null});
    if(status.case_id!==start.case_id)throw Error('The job does not match this case.');
    if(status.state==='done')return status;
    if(status.state!=='running')throw Error(status.error||'Processing stopped.');
    await new Promise(r=>setTimeout(r,1200));
  }
}
async function inboxCasesList() {
  const result=await api('/api/documents',{document:null});
  inboxCases=result.documents;
  const list=[...new Map(inboxCases.map(d=>[d.case_id,d.case_name])).entries()];
  $('#saved-cases').innerHTML=list.map(([id,name])=>{
    const files=inboxCases.filter(d=>d.case_id===id),mail=files.some(d=>d.document_id==='thread');
    const count=files.length-Number(mail);
    return '<button class="case-item" data-open="'+esc(id)+'"><span>'+esc(name.replace(/^Email: /,''))+
      '<small>'+(mail?'Email thread · ':'')+count+' '+(mail?'attachment':'report')+(count===1?'':'s')+' · '+esc(id.slice(-8))+'</small></span></button>';
  }).join('')||'<p>Your imported emails will appear here.</p>';
}
async function inboxHome() {
  mailRevision++;activeMail=null;ACTIVE_DOCUMENT=null;currentQuote=null;
  $('#approve-form').reset();clearPreview();$('#permission-bar').hidden=true;
  $('#col').replaceChildren();$('#qscol').replaceChildren();$('#proofcol').replaceChildren();
  document.body.classList.add('landing');mailError('');
  await inboxCasesList();
}
async function importMail(files) {
  if(processing)return;
  mailError('');
  if(files.length!==1 || !/\.(eml|msg)$/i.test(files[0].name) || files[0].size<1 || files[0].size>50*1024*1024)
    return mailError('Choose one EML or MSG file up to 50 MiB.');
  const f=files[0];
  processing=true;
  mailProgress('Importing your email','Checking the message, scanning attachments and verifying storage. This step runs locally at $0.');
  try {
    const r=await fetch('/api/mail/import',{method:'POST',headers:{'Content-Type':'application/octet-stream',
      'X-Mail-Format':f.name.slice(-3).toLowerCase(),'X-Token':encodeURIComponent(TOKEN),'X-Code-Encoding':'percent'},body:f});
    const info=await r.json();
    if(!r.ok)throw Error(info.error||'The email was refused.');
    if(!info.duplicate)await waitJob(info);
    await inboxCasesList();
    $('#mail-progress').close();
    await inboxSelect(info.case_id,['thread'],info.duplicate?'This email was already imported. Opened the saved case.':'');
  } catch(e){failMail(e);}
  finally{processing=false;}
}
async function inboxSelect(cid,ids=[],note='') {
  if(!cid)return inboxHome();
  const version=++mailRevision;
  const selected=inboxCases.filter(d=>d.case_id===cid);
  if(!selected.length)return inboxHome();
  const thread=selected.find(d=>d.document_id==='thread');
  if(!ids.length)ids=[(thread||selected[0]).document_id];
  activeMail=thread?{id:cid,name:thread.case_name.replace(/^Email: /,''),files:selected.length-1,note}:null;
  P.set('case_id',cid);P.delete('document_id');for(const id of ids)P.append('document_id',id);
  $('#report-picker').open=false;
  $('#permission-bar').hidden=true;$('#q').value='';$('#send').disabled=true;
  $('#qscol').replaceChildren();delete $('#qscol').dataset.done;
  $('#proofcol').replaceChildren();$('#col').replaceChildren();emptyPage();
  $('#qs').scrollTop=0;$('#proof').scrollTop=0;
  const ready=await loadDocuments();
  if(version!==mailRevision)return;
  if(!ready)throw Error('Select a case and at least one document.');
  document.body.classList.remove('landing');
  $('#tQs').disabled=!thread;
  $('#apply-documents').textContent='Use selected sources';
  $('#report-choice-label').textContent=ids.length===1&&ids[0]==='thread'?'Thread only':ids.length+(ids.length===1?' source':' sources');
  $('#tQs').textContent='Conversation';
  $('#q').placeholder='Ask about the selected documents';
  $('#send').textContent='Review cost';
  $('#restart').textContent='New chat';
  $('#inbox-return').textContent='‹ Inbox';
  $('#tProof').disabled=ids.length>1;
  if(!thread){tab('proof');$('#send').disabled=true;return;}
  welcome();tab('qs');
}
function loadMailHistory(){
  const version=mailRevision;
  return api('/api/history?session='+encodeURIComponent(SESSION)).then(h=>{
    if(version!==mailRevision)return;
    welcome();
    for(const t of h.turns)add(turnHTML(t.record,t.request_id));
  });
}
async function inboxAfterReview(){
  if(!activeMail)return;
  activeMail.note='Attachment choices saved. Review the conversation before asking a follow-up.';
  tab('qs');
}
function inboxPanel(c) {
  if(!activeMail)return;
  const docs=inboxCases.filter(d=>d.case_id===activeMail.id);
  const panel=$('#page');
  panel.innerHTML='<section class="mail-side"><div class="kicker">Case files</div><h2>Sources</h2>'+
    docs.map(d=>'<div class="r4-file"><strong>'+esc(d.document_name)+'</strong><small>'+
        esc(d.document_id==='thread'?'Message history':({ignore:'Do not use',consider:'Permitted',limited:'Limited use'})[(c.files||[]).find(x=>x.document_id===d.document_id)?.decision]||'Permission pending')+
      '</small></div>').join('')+'<p>Choose a citation to see the original message here.</p></section>';
}
async function inboxResult(c) {
  if(!activeMail || c.case_id!==activeMail.id)return;
  const version=mailRevision, root=$('#qscol');
  const byId=new Map((c.acts||[]).map(a=>[a.id,a]));
  const citation=(id,label,span)=>'<button type="button" class="src email" data-case="'+esc(c.case_id)+
    '" data-document="thread" data-ids="'+esc(id)+'" data-span="'+esc(JSON.stringify(span||null))+'" data-rid="">'+esc(label)+'</button>';
  const show=id=>{
    const a=byId.get(id);
    if(!a)return '<p class="gap">Missing citation</p>';
    return '<div class="r4-evidence"><p>'+esc(a.quote)+'</p>'+citation(a.message,a.message+' · '+a.sender+' · '+a.kind+' · '+a.state,a.span)+'</div>';
  };
  const block=(title,rows,empty)=>'<section class="r4-block"><h2>'+esc(title)+'</h2>'+(rows||'<p class="muted">'+esc(empty)+'</p>')+'</section>';
  const pending=c.review?.status==='pending';
  const analysed=Array.isArray(c.acts);
  const heading='<div class="r4-result-head"><span class="kicker">Email review</span><span class="r4-state '+
    (c.status==='partial'||pending?'warn':'')+'">'+(pending?'Review attachments':analysed?(c.status==='ok'?'Analysed':'Partial analysis'):'Imported locally')+'</span></div>'+
    '<h1>'+esc(activeMail.name)+'</h1>';
  let html=heading;
  if(activeMail.note){html+='<p role="status">'+esc(activeMail.note)+'</p>';activeMail.note='';}
  if(!analysed){
    html+='<div class="r4-overview"><h2>Review this conversation</h2><p>Identify decisions, changed instructions, action owners and unanswered questions. Each finding links to its message.</p>'+
      '<div class="r4-table"><span>Local import</span><strong>$0.00</strong><span>Available attachments</span><strong>'+activeMail.files+
      '</strong></div><button class="primary" id="analyse-email">Analyse conversation</button><p class="muted">Review costs before anything is sent to Anthropic.</p></div>'+
      '<button class="link" id="check-import">Inspect import and file checks →</button>';
    if(c.stale_file_policy)html+='<p class="gap">'+esc(c.reason)+'</p>';
    root.innerHTML=html;$('#analyse-email').onclick=()=>beginQuote({action:'analysis',case_id:c.case_id});
    $('#check-import').onclick=()=>tab('proof');$('#send').disabled=true;
    $('#col').innerHTML='<div class="welcome"><h1>Analyse the thread first.</h1><p>Review the scope and cost before asking questions.</p><button class="primary" id="ask-analysis">Review conversation</button></div>';
    $('#ask-analysis').onclick=()=>tab('qs');
    inboxPanel(c);return;
  }
  html+='<div class="r4-table"><span>Messages analysed</span><strong>'+Object.keys(c.act_counts||{}).length+'</strong>'+
    '<span>Recorded analysis cost</span><strong>'+money(c.cost_usd)+'</strong></div>';
  if(pending)html+='<section class="r4-overview"><h2>Attachment decision needed</h2><p>Questions stay paused until you confirm how the files may be used.</p><button class="primary" id="open-review">Review attachments</button></section>';
  else {
    html+='<button class="primary" id="start-ask">Ask a follow-up</button>';
    if(activeMail.files&&ACTIVE_DOCUMENT.document_ids.join()==='thread')
      html+='<p class="muted">Only the email thread is selected. Open <b>Thread only</b> above to include permitted files.</p>';
  }
  if(c.held?.length)html+=block('Items to review',c.held.map(item=>'<p class="gap">'+esc(item.reason||'Needs review')+'</p>').join(''));
  html+=block('Decisions',(c.decisions||[]).map(show).join(''),'No current decisions identified.');
  html+=block('Actions',Object.entries(c.actions||{}).map(([owner,ids])=>'<h3>'+esc(owner)+'</h3>'+ids.map(show).join('')).join(''),'No assigned actions identified.');
  html+=block('Open questions',(c.open_questions||[]).map(id=>{
    const a=byId.get(id);
    return show(id)+(!pending&&a?.state==='current'&&a.quote?.length<=2000?'<button class="link r4-draft" data-draft="'+esc(a.quote)+'">Review this question →</button>':'');
  }).join(''),'No open questions identified.');
  html+=block('What changed',(c.overrides||[]).map(o=>'<details><summary>'+(o.certain?'Superseded or answered':'Uncertain chronology')+'</summary>'+show(o.previous)+show(o.by)+'</details>').join(''),'No changes identified.');
  html+=block('Participants',(c.participants||[]).map(p=>'<p><strong>'+esc(p.name||p.address)+'</strong> '+esc(p.address)+'</p>'+
      (p.roles||[]).map(r=>citation(r.message,r.role+' · '+r.message,r.span)).join('')).join(''),'No participants identified.');
  if(c.files?.length)html+=block('Attachment use',c.files.map(f=>'<div class="r4-evidence"><p><strong>'+esc(f.name)+'</strong> · '+esc(f.decision)+(f.purpose?' · '+esc(f.purpose):'')+'</p>'+
    '<p>'+esc(f.reason||'')+'</p>'+(f.act?show(f.act):f.message?citation(f.message,'View instruction · '+f.message):'')+'</div>').join(''));
  html+=block('Cited summary',(c.summary||[]).map(l=>l.acts.map(show).join('')).join(''),'No supported summary statements.');
  if(!pending&&c.review?.status==='confirmed'&&!c.implied?.length&&!c.acts.some(a=>a.kind==='ask')){
    const drafts=[...new Set(c.acts.filter(a=>a.state==='current'&&['decide','approve','reject','request','inform'].includes(a.kind))
      .map(a=>a.implied).filter(q=>typeof q==='string'&&q.trim()&&q.length<=2000))];
    if(drafts.length)html+=block('Implied questions','<p>These were paused during attachment review. Select a draft to check it before approving an answer.</p>'+
      drafts.map(q=>'<p><button class="link" data-draft="'+esc(q)+'">'+esc(q)+'</button></p>').join(''));
  }
  if(c.implied?.length)html+=block('Implied questions',c.implied.map(item=>{
    const a=item.answer;
    return (a.steps_log?auditedAnswer(a,'implied-'+a.checkpoint_id):'<h3>'+esc(item.question)+'</h3><p>'+esc(a.status)+' · '+esc(a.reason)+'</p>')+item.acts.map(show).join('');
  }).join(''));
  root.innerHTML=html;inboxPanel(c);$('#send').disabled=pending;
  if(pending){
    $('#open-review').onclick=()=>reviewAttachments().catch(failMail);
    if(!$('#permissions').open&&!activeMail.prompted){activeMail.prompted=true;await reviewAttachments();}
  }else{
    $('#start-ask').onclick=()=>{tab('ask');$('#q').focus();};
    if(version===mailRevision)await loadMailHistory().catch(()=>{
      if(version===mailRevision){$('#send').disabled=true;$('#col').textContent='Conversation history unavailable. Check the case and permissions before asking a question.';}
    });
  }
}
function inboxAsk(question,resume) {
  if(!activeMail || !ACTIVE_DOCUMENT)return;
  return beginQuote({case_id:activeMail.id,action:'question',question,session:SESSION,
    documents:[...ACTIVE_DOCUMENT.document_ids],resume:resume||null});
}
async function beginQuote(spec){
  if(processing)return;
  processing=true;
  mailProgress('Checking the case','Verifying the original email, evidence, permissions and budget. No model calls yet.');
  try{
    const quote=await api('/api/mail/quote',{method:'POST',document:null,body:JSON.stringify(spec)});
    const analysis=quote.action==='analysis', d=$('#mail-approval');
    currentQuote={quote,spec};
    $('#approve-form').reset();d.querySelector('.mail-error').textContent='';
    $('#case-limit').hidden=!analysis;$('#mail-budget').disabled=!analysis;
    $('#approval-title').textContent=analysis?'Analyse conversation':'Review follow-up';
    $('#mail-approve').textContent=analysis?'Approve analysis':'Approve question';
    $('#quote-detail').innerHTML='<div class="quote-card"><strong>'+esc(quote.subject)+'</strong><small>'+
       quote.message_count+(quote.message_count===1?' message · ':' messages · ')+quote.attachment_count+(quote.attachment_count===1?' attachment · ':' attachments · ')+esc(quote.case_id.slice(-8))+'</small>'+
       (analysis?'':'<p>'+esc(spec.question)+'</p>')+'<details><summary>Review scope</summary>'+quote.sources.map(x=>'<small>'+esc(x)+'</small>').join('')+'</details></div>'+
       (analysis?'<p>Initial text estimate <b>≈ '+money(quote.estimate)+'</b>. Implied answers, page reads and retries can cost extra within your limit.</p>':
       '<p>Recorded case spend <b>'+money(quote.spent)+'</b>. Follow-up cost varies with document reads.</p>')+
       '<p>Anthropic receives message text, participant details, file names and, where permitted, source excerpts or page images. Estimates use bundled model rates.</p>';
    const calculate=()=>{
      const amount=$('#mail-budget').valueAsNumber;
      $('#mail-ceiling').textContent=analysis?(amount>0&&amount<=2?'Stop new reservations at '+money(amount*.8)+' (80% of this budget, including follow-ups).':'The case limit covers analysis and follow-ups. A 20% reserve applies.'):'Remaining question allowance '+money(quote.remaining)+' within the original case budget.';
    };
    $('#mail-budget').oninput=calculate;calculate();$('#mail-progress').close();d.showModal();d.scrollTop=0;
  }catch(e){failMail(e);}
  finally{processing=false;}
}
async function submitApproval(e){
  e.preventDefault();
  if(!currentQuote||processing)return;
  const {quote,spec}=currentQuote;
  const cents=spec.action==='analysis'?Math.round($('#mail-budget').valueAsNumber*100):quote.cents;
  if(!$('#mail-agree').checked||!Number.isInteger(cents)||cents<1||cents>200)return;
  const body=JSON.stringify({approved:true,token:quote.token,cents,key:$('#provider-key').value.trim()});
  $('#provider-key').value='';currentQuote=null;$('#mail-approval').close();
  processing=true;
  mailProgress(spec.action==='analysis'?'Analysing conversation':'Checking your question','This request is running under the approved case budget. Keep the local app running.');
  try{
    const start=await api('/api/mail/confirm',{method:'POST',document:null,body});
    const done=await waitJob(start);
    $('#mail-progress').close();
    if(spec.action==='analysis'){
      await inboxSelect(spec.case_id,['thread'],'Analysis '+done.outcome+' · Recorded '+money(done.cost)+'.');
    }else{
      if(!spec.resume){$('#q').value='';grow();}
      await loadMailHistory();
      add('<p class="muted" role="status">Recorded for this request '+money(done.cost)+' · Case total '+money(done.spent)+'</p>');
    }
  }catch(e){failMail(e);}
  finally{processing=false;}
}
function inboxBoot(){
  const d=$('#mail-login'),drop=$('#drop-mail');
  document.querySelector('header').insertAdjacentHTML('afterbegin','<button class="link" id="inbox-return">‹ Inbox</button>');
  $('#inbox-return').onclick=()=>inboxHome().catch(failMail);
  $('#mail-pdfs').onclick=()=>$('#upload-open').click();
  $('#refresh-cases').onclick=()=>inboxHome().catch(failMail);
  $('#saved-cases').onclick=e=>{const choice=e.target.closest('[data-open]');if(choice)inboxSelect(choice.dataset.open).catch(failMail);};
  $('#dismiss-progress').onclick=()=>$('#mail-progress').close();
  $('#mail-input').onchange=e=>{const files=Array.from(e.target.files);e.target.value='';importMail(files);};
  drop.ondragover=e=>{e.preventDefault();drop.classList.add('over');};
  drop.ondragleave=()=>drop.classList.remove('over');
  drop.ondrop=e=>{e.preventDefault();drop.classList.remove('over');importMail(e.dataTransfer.files);};
  $('#cancel-approval').onclick=()=>$('#mail-approval').close();
  $('#mail-approval').onclose=()=>{currentQuote=null;$('#approve-form').reset();};
  $('#approve-form').onsubmit=submitApproval;
  d.oncancel=e=>e.preventDefault();
  $('#unlock').onsubmit=async e=>{
    e.preventDefault();TOKEN=$('#local-code').value;$('#local-code').value='';
    try{await inboxHome();d.close();}catch(err){TOKEN='';d.querySelector('.mail-error').textContent='Unable to open. Check the access code and local server.';}
  };
  d.showModal();
}
