/* Optional Playwright UI regression. Synthetic data and local route interception only. */
const {chromium}=require('playwright');
const fs=require('fs'),assert=require('node:assert/strict');
const read=f=>fs.readFileSync(__dirname+'/app/pipeline/'+f,'utf8');
const html=read('ui.html').replace(/<link [^>]*fonts\.google[^>]*>/g,'').replace('</head>',()=>'<style>'+read('inbox.css')+'</style></head>').replace('<body>',()=>'<body class="workspace landing">'+read('inbox.html')).replace('/* local inbox */',()=>read('inbox.js'));
const cid='email-8c01348d713afbc8823ad989',subject='Email: Harbour expansion review';
const docs=['Email thread','Harbour estimates.xlsx','Indicative budget.pdf'].map((document_name,i)=>({case_id:cid,document_id:['thread','01','02'][i],case_name:subject,document_name}));
const acts=['We approved the revised budget for the east pier.','Mira will send the cost schedule on Friday.','Does that include the new lighting?'].map((quote,i)=>({id:'A'+i,quote,kind:['approve','request','ask'][i],message:'M'+(i+1),span:[0,quote.length],state:'current',sender:['Priya Shah','Mira Chen','Omar Bell'][i]}));
const rows=[{name:'Harbour estimates.xlsx',document_id:'01',reason:'Review the scope of the revised estimate.',options:['ignore','limited','consider'],message:'M2',quote:'Use the revised estimate for the east pier only.'},{name:'Indicative budget.pdf',document_id:'02',reason:'The sender excluded the draft budget.',options:['ignore']}];
(async()=>{
 const browser=await chromium.launch({executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH,args:['--disable-background-networking'],headless:true});
 try{
 for(const width of [1360,390,820]){
 const page=await browser.newPage({viewport:{width,height:width===390?844:900},serviceWorkers:'block'});
 let stage=0,pending=true,paid=0,turns=[],errors=[],kind='';page.setDefaultTimeout(4000);
 page.on('pageerror',e=>errors.push(e.message));
 await page.route('**/*',async route=>{
  const req=route.request(),u=new URL(req.url()),p=u.pathname;
  if(u.hostname!=='offline.invalid'){errors.push('Unexpected external request');return route.abort();}
  const send=(json,status=200)=>route.fulfill({json,status});
  if(p==='/')return route.fulfill({body:html,contentType:'text/html',headers:{'Content-Security-Policy':"default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"}});
  if(p==='/api/documents')return send({documents:stage?docs:[]});
  if(p==='/api/mail/import'){stage=1;return send({job:'test',case_id:cid});}
  if(p==='/api/mail/jobs/test')return send({case_id:cid,state:'done',outcome:'ok',cost:.019,spent:.023});
  if(p==='/api/mail/quote'){
   kind=req.postDataJSON().action;
   return send({action:kind,case_id:cid,subject,estimate:.0052,message_count:3,attachment_count:2,sources:docs.map(d=>d.document_name),token:'simulated',cents:25,spent:.019,remaining:.181});
  }
  if(p==='/api/mail/confirm'){
   assert.equal(req.postDataJSON().approved,true);assert.equal(req.postDataJSON().cents,25);paid++;stage=2;
   if(kind==='question')turns=[{record:{question:'Who approved the revised budget?',answer:{answer:'Priya Shah approved the budget.',claims:[]},status:'VERIFIED'},request_id:'done'}];
   return send({job:'test',case_id:cid});
  }
  if(p==='/api/conversation')return send(stage<2?{case_id:cid,status:'held'}:{case_id:cid,status:'ok',review:{status:pending?'pending':'confirmed'},cost_usd:.019,act_counts:{M1:1,M2:1,M3:1},decisions:['A0'],actions:{'Mira Chen':['A1']},open_questions:['A2'],participants:[{name:'Priya Shah',address:'pri@example.org',roles:[]}],files:rows.map((r,i)=>({...r,decision:i?'ignore':'consider'})),summary:[{acts:['A0','A1']}],acts});
  if(p==='/api/permissions'){
   if(req.method()==='POST'){pending=false;return send({case_id:cid});}
   return send({case_id:cid,can_confirm:true,review:pending?{status:'pending',revision:'a',rows}:null});
  }
  if(p==='/api/history')return send({turns});
  if(p==='/api/source')return send({type:'email',sent:'11 Dec 2026',from:'Priya Shah',body:acts[0].quote+' Please check the attachments before replying.'});
  if(p==='/favicon.ico')return route.fulfill({status:204});errors.push(p);return route.abort();
 });
 const shot=async label=>{
  await page.waitForTimeout(120);
  if(await page.locator('#local-code').inputValue())throw Error('Access code field is not blank');
  if(await page.locator('#provider-key').inputValue())throw Error('Credential field is not blank');
  const over=await page.evaluate(()=>Array.from(document.querySelectorAll('body,header,dialog[open],#qs,#mail-home')).filter(x=>x.clientWidth&&x.scrollWidth>x.clientWidth+1).map(x=>[x.id,x.clientWidth,x.scrollWidth]));
  assert.deepEqual(over,[],label+' overflow at '+width);
  if(process.env.VISUAL_DIR) await page.screenshot({path:process.env.VISUAL_DIR+'/'+label+'-'+width+'.png'});
 };
 await page.goto('http://offline.invalid/');await shot('login');
 await page.fill('#local-code','local-test');await page.click('#unlock button');await page.waitForSelector('#mail-login',{state:'hidden'});
 await shot('inbox');
 await page.setInputFiles('#mail-input',{name:'rejected.zip',mimeType:'application/zip',buffer:Buffer.from('test')});assert.equal(await page.locator('#mail-notice').isVisible(),true);
 await page.setInputFiles('#mail-input',{name:'harbour.eml',mimeType:'message/rfc822',buffer:Buffer.from('From: test@example.org')});
 await page.waitForSelector('#analyse-email');assert.equal(await page.locator('#report-choice-label').textContent(),'Thread only');await shot('imported');
 await page.click('#analyse-email');await page.fill('#mail-budget','0.25');await shot('cost');
 await page.fill('#provider-key','simulated-value');await page.click('#cancel-approval');await page.waitForTimeout(160);
 assert.equal(await page.inputValue('#provider-key'),'');assert.equal(paid,0);
 await page.click('#analyse-email');await page.fill('#mail-budget','0.25');
 const approve=async()=>{await page.fill('#provider-key','simulated-value');await page.check('#mail-agree');await page.click('#mail-approve');};
 await approve();await page.waitForSelector('#permissions[open]');assert.equal(await page.locator('#permission-rows select').last().locator('option').count(),2);await shot('review');
 await page.locator('#permission-rows select').first().selectOption('consider');await page.click('#permission-form button[type=submit]');
 await page.waitForSelector('#start-ask');await shot('results');
 await page.locator('#qscol .src').first().click();await page.waitForSelector('#page mark');assert.equal(await page.locator('#page mark').innerText(),acts[0].quote);await shot('citation');
 if(width<=900)await page.click('#page .pv-close');
 await page.click('#start-ask');await page.fill('#q','Who approved the revised budget?');await page.click('#send');
 await page.waitForSelector('#mail-approval[open]');await shot('followup');await approve();
 await page.waitForSelector('#col [role=status]');assert.equal(paid,2);assert.deepEqual(errors,[]);
 await page.click('#inbox-return');await page.waitForSelector('.case-item');await shot('saved');
 console.log(width,'OK, no browser errors');await page.close();
 }
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
