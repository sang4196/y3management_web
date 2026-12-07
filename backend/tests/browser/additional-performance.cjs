'use strict';
const fs=require('fs'),path=require('path'),root=process.env.Y3_BROWSER_RUN;
const checks={},read=name=>JSON.parse(fs.readFileSync(path.join(root,name)));
let stage='start',browser;
(async()=>{try{
 const {chromium}=require(path.join(root,'playwright-core')),cfg=read('input.json');
 browser=await chromium.launch({executablePath:path.join(root,'browser-binaries/chrome'),
  headless:true,chromiumSandbox:true,args:['--no-proxy-server','--disable-background-networking']});
 const ctx=await browser.newContext({ignoreHTTPSErrors:false,viewport:{width:390,height:844}});
 const p=await ctx.newPage(),id=()=>p.evaluate(()=>crypto.randomUUID());
 await p.goto(cfg.origin+'/login');await p.locator('#identifier').fill('master.test');
 await p.locator('#password').fill(cfg.masterPassword);await p.locator('#password-form button').click();
 await p.locator('#performance-link').waitFor();
 async function api(route,body){return p.evaluate(async({route,body})=>{
  const me=await(await fetch('/api/v1/auth/me')).json(),headers={'X-Y3-Expected-Actor':me.account_id};
  if(body){const csrf=await(await fetch('/api/v1/auth/csrf',{headers:{'X-Y3-Client':'browser'}})).json();
   headers['Content-Type']='application/json';headers['X-CSRF-Token']=csrf.csrf_token;}
  const r=await fetch('/api/v1'+route,{method:body?'POST':'GET',headers,
    ...(body?{body:JSON.stringify(body)}:{})});return {status:r.status,body:await r.json()};},
    {route,body});}
 async function branch(code){const r=await api('/admin/branches',{code,name:'가상 '+code});
  if(r.status!==201)throw Error();return r.body.id;}
 const a=await branch('AP-A'),b=await branch('AP-B');
 const r=await api('/admin/trainers',{operation_id:await id(),home_branch_id:a,name:'가상 지급 대상',
  phone:'가상',rate_percent:0,fixed_amount_won:'0',base_salary_won:'0',
  base_salary_start_month:'2020-01'});if(r.status!==201)throw Error();
 const t=r.body.trainer.id,base='/admin/additional-performances/trainers/'+t,
 target='**/api/v1'+base+'/records',desc='가상 회원 유지',won='900719925474099312345678901';
 async function move(dest){const detail=await api('/admin/trainers/'+t);
  if((await api('/admin/trainers/'+t+'/home',{operation_id:await id(),
   destination_home_branch_id:dest,expected_trainer_version:detail.body.version})).status!==200)throw Error();}
 await p.locator('#performance-link').click();
 await p.waitForFunction(t=>document.querySelector('#trainer').value===t&&!document.querySelector('#trainer').disabled,t);
 checks.trusted_admin_mobile_entry=await p.evaluate(()=>isSecureContext&&
  document.documentElement.scrollWidth<=innerWidth&&document.querySelector('#day').type==='date');
 const day=await p.locator('#day').inputValue();
 const list=async()=>(await api(base+'/records?month='+day.slice(0,7)+'-01')).body;
 const submit=()=>p.locator('#save').click();
 const preview=async n=>{await submit();await p.waitForFunction(n=>
  !document.querySelector('#confirm').hidden&&document.querySelector('#interval').length===n+1&&
  !document.querySelector('#interval').disabled,n);};
 const pick=async index=>p.locator('#interval').selectOption({index:index+1});
 stage='hold';await p.locator('#description').fill(desc);await p.locator('#amount').fill(won);
 await preview(1);await p.locator('#hold').click();
 checks.unknown_abandons_without_credit=(await list()).length===0&&await p.locator('#confirm').isHidden();
 stage='home-order';await move(b);await move(a);await preview(3);
 const labels=await p.locator('#interval option').allTextContents();
 checks.three_proven_windows=labels[1].includes('첫 이동 전 · 가상 AP-A')&&
  labels[2].includes('1번째 이동 후 · 2번째 이동 전 · 가상 AP-B')&&
  labels[3].includes('2번째 이동 후 · 가상 AP-A')&&await p.locator('#save').isDisabled();
 await pick(1);await move(b);await preview(4);
 checks.stale_window_reconfirmed=await p.locator('#interval').inputValue()===''&&(await list()).length===0;
 await pick(2);let op,posts=0,committed=false;
 stage='lost-ack';
 const count=req=>{if(req.method()==='POST'&&req.url().endsWith('/api/v1'+base+'/records'))posts++;};
 p.on('request',count);
 async function clickDisabled(){const el=p.locator('#save');await el.scrollIntoViewIfNeeded();
  const box=await el.boundingBox();if(!box)throw Error();await p.mouse.click(box.x+8,box.y+8);}
 await p.route(target,async route=>{op=route.request().postDataJSON().operation_id;
  const res=await route.fetch();committed=res.status()===200&&(await res.json()).status==='registered';
  await route.abort('failed');},{times:1});
 await submit();await p.locator('#requests button').first().waitFor();
 await p.waitForFunction(()=>!document.querySelector('#requests button').disabled);
 const disabled=await p.locator('#save').isDisabled();await clickDisabled();await p.reload();
 await p.locator('#requests button').first().waitFor();
 await p.locator('#description').fill(desc);await p.locator('#amount').fill(won);
 await clickDisabled();await p.waitForLoadState('networkidle');p.off('request',count);
 checks.ack_loss_blocks_repeat_across_reload=committed&&posts===1&&disabled&&await p.locator('#save').isDisabled()&&
  await p.evaluate(({desc,won})=>![desc,won].some(v=>JSON.stringify(sessionStorage).includes(v)),{desc,won});
 await p.getByRole('button',{name:'결과 조회'}).click();
 await p.waitForFunction(()=>document.querySelector('#message').textContent.includes('등록 확인'));
 const receipt=(await api(base+'/operations/'+op)).body,rows=await list();
 checks.current_authority_and_historical_cost=receipt.cost_branch===a&&receipt.cost_branch_name==='가상 AP-A'&&
  rows.length===1&&rows[0].amount_won===won&&(await p.locator('#records').innerText()).includes('비용 지점 가상 AP-A')&&
  await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth);
 stage='explicit-close';await preview(4);await pick(1);let late;
 await p.route(target,async route=>{late=route.request().postDataJSON();await route.abort('failed');},{times:1});
 await submit();await p.getByRole('button',{name:'결과 조회'}).click();
 await p.waitForFunction(()=>document.querySelector('#message').textContent.includes('현재 확인할 수 없습니다'));
 await p.getByRole('button',{name:'미처리 요청 종료'}).click();
 await p.getByText('미처리 요청을 종료했습니다.',{exact:true}).waitFor();
 checks.explicit_close_rejects_late_post=(await api(base+'/records',late)).status===410&&
  (await list()).length===1&&await p.locator('#requests button').count()===0;
 stage='correction-edit-recovery';
 const destC=await branch('AP-C');
 const newT=await api('/admin/trainers',{operation_id:await id(),home_branch_id:a,name:'가상 수신 대상',
  phone:'가상',rate_percent:0,fixed_amount_won:'0',base_salary_won:'0',base_salary_start_month:'2020-01'});
 if(newT.status!==201)throw Error();
 const receiver=newT.body.trainer.id;
 const issue=await api('/admin/accounts',{login_id:'performance.receiver',branch_id:a});
 if(issue.status!==201)throw Error();
 const baContext=await browser.newContext({ignoreHTTPSErrors:false,viewport:{width:390,height:844}});
 const ba=await baContext.newPage();await ba.goto(issue.body.setup_link);await ba.locator('#password').fill(cfg.branchPassword);
 const complete=ba.waitForResponse(r=>r.url().endsWith('/auth/credentials/complete'));
 await ba.locator('#submit').click();if((await complete).status()!==204)throw Error();
 async function home(page,trainerId){await page.goto(cfg.origin+'/additional-performances');
  const select=page.locator('#trainer');await page.waitForFunction(()=>!document.querySelector('#trainer').disabled);
  await select.selectOption(trainerId);await page.waitForFunction(()=>!document.querySelector('#trainer').disabled);}
 await home(p,t);
 async function loadDetail(page,ident,button){
  const response=page.waitForResponse(r=>r.request().method()==='GET'&&
   new URL(r.url()).pathname.endsWith('/management/'+ident));
  await button.click();if((await response).status()!==200)throw Error();
  await page.waitForFunction(id=>!document.querySelector('#trainer').disabled&&
   !document.querySelector('#performance-detail').hidden&&
   document.querySelector('#selected-record').textContent.includes(id),ident);
 }
 const open=(page,ident)=>loadDetail(page,ident,page.locator('button[data-manage="'+ident+'"]'));
 const apply=page=>page.locator('#apply-action').click();
 async function done(page,label){await page.getByText(label,{exact:true}).waitFor();}
 async function firstAck(page){return page.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/actions'));}
 await open(p,op);await p.locator('#new-description').fill('가상 정정 내용');
 await p.locator('#new-amount').fill('30123');await p.locator('#action-reason').fill('가상 정정 사유');
 let edits=0;const sent=req=>{if(req.method()==='POST'&&req.url().endsWith('/actions'))edits++;};
 p.on('request',sent);
 await p.route('**/actions',async route=>{const response=await route.fetch();if(response.status()!==200)throw Error();
  await route.abort('failed');},{times:1});
 await apply(p);await p.locator('#requests button').first().waitFor();
 await home(p,t);await open(p,op);await p.locator('#new-description').fill('가상 정정 내용');
 await p.locator('#new-amount').fill('30123');await p.locator('#action-reason').fill('가상 정정 사유');
 const held=await p.locator('#apply-action').isDisabled();
 await p.getByRole('button',{name:'결과 조회'}).click();await done(p,'내용·금액 수정 처리 완료.');
 await open(p,op);
 checks.correction_ack_original_and_current=held&&edits===1&&(await p.locator('#original-record').innerText()).includes(won)&&
  (await p.locator('#selected-record').innerText()).includes('30123원')&&
  (await p.locator('#events').innerText()).includes('가상 정정 사유');
 p.off('request',sent);
 stage='atomic-replacement';
 await p.locator('#kind').selectOption('replace');await p.locator('#new-trainer').selectOption(t);
 await p.locator('#action-reason').fill('가상 구간 정정');await apply(p);
 await p.locator('#action-confirm').waitFor();await p.locator('#action-interval').selectOption({index:2});
 const swapping=firstAck(p);await apply(p);const swapped=await (await swapping).json();
 await done(p,'취소와 재등록 처리 완료.');const newId=swapped.receipt.operation_id;
 await open(p,op);
 checks.atomic_replacement_linked=(await p.locator('#replacement-status').innerText()).includes('연결 재등록 완료')&&
  (await p.locator('#linked-records').innerText()).includes(newId)&&(await list()).length===1;
 await loadDetail(p,newId,p.locator('#linked-records button'));
 stage='handoff-redirect';
 await p.locator('#kind').selectOption('offer');await p.locator('#destination').selectOption(destC);
 await p.locator('#action-reason').fill('가상 대상 오류');
 const offering=firstAck(p);await apply(p);const offerId=(await (await offering).json()).receipt.operation_id;
 await p.getByText('재등록 대기입니다. 인계번호 '+offerId,{exact:true}).waitFor();
 await open(p,newId);if(await p.locator('#handoff-id').inputValue()!==offerId)throw Error();
 await p.locator('#kind').selectOption('redirect');await p.locator('#destination').selectOption(a);
 await p.locator('#action-reason').fill('가상 수신 지점 정정');
 const redirecting=firstAck(p);await apply(p);const ticket=(await (await redirecting).json()).receipt.operation_id;
 await p.getByText('수신 지점을 변경했습니다. 이전 번호는 종료되었습니다. 새 인계번호 '+ticket,{exact:true}).waitFor();
 await open(p,newId);
 checks.reroute_replaces_code_and_keeps_zero=await p.locator('#handoff-id').inputValue()===ticket&&ticket!==offerId&&
  (await p.locator('#events').innerText()).includes('가상 수신 지점 정정')&&(await list()).length===0;
 stage='receiving-branch';
 await ba.goto(cfg.origin+'/login');await ba.locator('#identifier').fill('performance.receiver');
 await ba.locator('#password').fill(cfg.branchPassword);await ba.locator('#password-form button').click();
 await ba.locator('#performance-link').click();
 const button=ba.locator('button[data-offer="'+ticket+'"]');await button.waitFor();
 const protectedInbox=!(await ba.locator('main').innerText()).includes('가상 정정 내용')&&
  !(await ba.locator('main').innerText()).includes('30123')&&
  await ba.locator('#trainer option[value="'+t+'"]').count()===0;
 await button.click();await ba.locator('#new-trainer').selectOption(receiver);
 const blank=await ba.locator('#new-amount').inputValue()==='';
 await ba.locator('#new-amount').fill('23000');await ba.locator('#new-description').fill('가상 올바른 대상 보상');
 await apply(ba);await ba.locator('#action-confirm').waitFor();
 await ba.locator('#action-interval').selectOption({index:1});
 const claiming=firstAck(ba);await apply(ba);const claimed=(await (await claiming).json()).receipt.operation_id;
 await done(ba,'수신한 실적 재등록 처리 완료.');await open(ba,claimed);
 checks.receiving_branch_privacy_and_single_payment=protectedInbox&&blank&&await button.count()===0&&
  await ba.locator('#linked-records button').count()===0&&(await ba.locator('#selected-record').innerText()).includes('23000원')&&
  (await api('/admin/additional-performances/trainers/'+receiver+'/records?month='+day.slice(0,7)+'-01')).body.length===1;
 stage='scope-loss-clears-selectors';
 const priorHome=await api('/admin/trainers/'+receiver);
 if((await api('/admin/trainers/'+receiver+'/home',{operation_id:await id(),
   expected_trainer_version:priorHome.body.version,destination_home_branch_id:b})).status!==200)throw Error();
 const denied=ba.waitForResponse(r=>new URL(r.url()).pathname.endsWith('/management/'+claimed));
 await ba.locator('button[data-manage="'+claimed+'"]').click();if((await denied).status()!==404)throw Error();
 await ba.waitForFunction(()=>!document.querySelector('#trainer').disabled&&
   document.querySelector('#trainer').options.length===0);
 checks.current_scope_loss_clears_both_selectors=await ba.locator('#new-trainer option').count()===0&&
   await ba.locator('#destination option').count()===0&&await ba.locator('#performance-detail').isHidden()&&
   !(await ba.locator('main').innerText()).includes('23000원');
 await baContext.close();
 for(const key of read('required-checks.json'))if(checks[key]!==true)throw Error();
 fs.writeFileSync(path.join(root,'browser-results.json'),JSON.stringify({checks,browser:browser.version()}));
}catch{console.error('WORKFORCE_BROWSER_FAILED stage='+stage);
 console.error('WORKFORCE_DIAGNOSTIC='+JSON.stringify(checks));process.exitCode=1;}
finally{if(browser)await browser.close();}})();
