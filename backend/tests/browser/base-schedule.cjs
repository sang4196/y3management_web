 'use strict';
const fs=require('fs'),path=require('path'),R=process.env.Y3_BROWSER_RUN;
const checks={},required=JSON.parse(fs.readFileSync(path.join(R,'required-checks.json')));
let stage='start';
(async()=>{let browser;const releases=[];try{
const {chromium}=require(path.join(R,'playwright-core'));
const cfg=JSON.parse(fs.readFileSync(path.join(R,'input.json')));
browser=await chromium.launch({executablePath:path.join(R,'browser-binaries/chrome'),headless:true,
chromiumSandbox:true,args:['--no-proxy-server','--disable-background-networking']});
const context=await browser.newContext({ignoreHTTPSErrors:false}),p=await context.newPage();
stage='login';await p.goto(cfg.origin+'/login');checks.trusted_https=await p.evaluate(()=>isSecureContext);
await p.locator('#identifier').fill('master.test');await p.locator('#password').fill(cfg.masterPassword);
const login=p.waitForResponse(r=>r.url().endsWith('/auth/login'));
await p.locator('#password-form button').click();checks.actual_master_login=(await login).status()===204;
async function api(route,body){return p.evaluate(async({route,body})=>{
 const me=await(await fetch('/api/v1/auth/me')).json();let headers={'X-Y3-Expected-Actor':me.account_id};
 if(body){const c=await(await fetch('/api/v1/auth/csrf',{headers:{'X-Y3-Client':'browser'}})).json();
 headers={...headers,'Content-Type':'application/json','X-CSRF-Token':c.csrf_token};}
 const r=await fetch('/api/v1'+route,{method:body?'POST':'GET',headers,...(body?{body:JSON.stringify(body)}:{})});
 return {status:r.status,body:await r.json()};},{route,body});}
stage='setup';const branch=await api('/admin/branches',{code:'BASE',name:'기본급 가상지점'});
if(branch.status!==201)throw Error();
const reg=await api('/admin/trainers',{operation_id:await p.evaluate(()=>crypto.randomUUID()),
 name:'기본급 가상트레이너',phone:'example',home_branch_id:branch.body.id,
 rate_percent:0,fixed_amount_won:'0',base_salary_won:'100',base_salary_start_month:'2020-01'});
if(reg.status!==201)throw Error();const id=reg.body.trainer.id,base='/admin/trainers/'+id;
await p.setViewportSize({width:390,height:844});await p.goto(cfg.origin+'/trainers');
const box=p.locator('[data-base-trainer="'+id+'"]');await box.waitFor({state:'visible'});
checks.lazy_panel=await box.locator('[data-base-panel]').count()===0;
await box.locator('[data-base-open]').click();
async function ready(){await box.locator('[data-base-create]').waitFor({state:'visible'});
 await p.waitForFunction(id=>{const b=document.querySelector('[data-base-trainer="'+id+'"] [data-base-create]');return b&&!b.disabled;},id);}
await ready();checks.initial_anchor=(await box.locator('[data-base-anchor]').textContent()).includes('100원 / 2020-01');
await box.locator('[data-base-basis]').fill('2019-12');await box.locator('[data-base-refresh]').click();await ready();
checks.before_anchor_absence=(await box.locator('[data-base-effective]').textContent()).includes('없음');
await box.locator('[data-base-basis]').fill('2090-06');await box.locator('[data-base-refresh]').click();await ready();
await box.locator('[data-base-start]').fill('2090-01');await box.locator('[data-base-amount]').fill('100');
stage='create';await box.locator('[data-base-create]').click();await ready();
const first=await api(base+'/base-schedule?basis_month=2090-06');const cid=first.body.items[0].change_id;
checks.same_amount_boundary=first.body.base_ledger_version===2&&first.body.general_setting.change_id===cid;
let row=box.locator('[data-base-change="'+cid+'"]');await row.locator('[data-base-edit-amount]').fill('0');
stage='edit';await row.locator('[data-base-edit]').click();await ready();
checks.edit_zero=(await api(base+'/base-schedule?basis_month=2090-06')).body.general_setting.planned_amount_won==='0';
await row.locator('[data-base-edit]').click();await ready();
checks.edit_noop=(await api(base+'/base-schedule?basis_month=2090-06')).body.base_ledger_version===3;
let dialogText='';p.on('dialog',dialog=>{dialogText=dialog.message();dialog.accept();});stage='cancel';await row.locator('[data-base-cancel]').click();await ready();
const canceled=(await api(base+'/base-schedule?basis_month=2090-06')).body;
checks.cancel_retains_amount=!canceled.items[0].active&&canceled.items[0].planned_amount_won==='0'&&
(await row.textContent()).includes('적용 금액 아님');
checks.cancel_effective_anchor=canceled.general_setting.is_initial&&canceled.general_setting.planned_amount_won==='100'&&dialogText.includes('2090-01 / 0원');
await box.locator('[data-base-amount]').fill('7');await box.locator('[data-base-create]').click();await ready();
checks.vacated_new_identity=(await api(base+'/base-schedule?basis_month=2090-06')).body.general_setting.change_id!==cid;
stage='receipt';await box.locator('[data-base-check]').click();await ready();
checks.receipt_reconciles=(await box.locator('[data-base-result]').textContent()).includes('작업 당시 create');
const history=(await api(base+'/base-schedule-history')).body;
checks.history_preserved=history.total===5&&history.items.map(x=>x.kind).join(',')==='initial,create,edit,cancel,create';
// Hold only the first old plan response; a second refresh publishes the external new ledger.
stage='stale';let release,observed;const gate=new Promise(r=>release=r),seen=new Promise(r=>observed=r);
releases.push(release);let held=false;
const routePattern='**/api/v1/admin/trainers/'+id+'/base-schedule?*';
await p.route(routePattern,async route=>{if(held){await route.continue();return;}held=true;
 const response=await route.fetch();observed();await gate;try{await route.fulfill({response});}catch{}});
try{await box.locator('[data-base-refresh]').click();await seen;
 const old=(await api(base+'/base-schedule?basis_month=2090-06')).body;
 const changed=await api(base+'/base-schedule/changes',{operation_id:await p.evaluate(()=>crypto.randomUUID()),
 expected_base_ledger_version:old.base_ledger_version,expected_trainer_version:old.trainer_version,
 start_month:'2091-01',planned_amount_won:'9'});if(changed.status!==200)throw Error();
 release();await ready();
 // Old load is internally inconsistent with the audit read or remains a version5 CAS;
 // either refuses publication or a subsequent stale write must be rejected.
 const fresh=await api(base+'/base-schedule?basis_month=2090-06');
 await box.locator('[data-base-start]').fill('2092-01');
 await box.locator('[data-base-amount]').fill('10');
 const staleResponse=p.waitForResponse(r=>r.url().endsWith('/base-schedule/changes')&&r.request().method()==='POST');
 await box.locator('[data-base-create]').click();const rejected=await staleResponse;
 await p.waitForFunction(id=>document.querySelector('[data-base-trainer="'+id+'"] [data-base-result]')
 .textContent.includes('불명확'),id);
 checks.stale_read_rejected=fresh.body.base_ledger_version===6&&rejected.status()===409&&
 await box.locator('[data-base-create]').isDisabled();

}finally{release();await p.unroute(routePattern);}
checks.mobile_no_overflow=await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth);

stage='monthly-entry';
await box.locator('a[href^="/monthly-base?trainer="]').click();
await p.waitForURL('**/monthly-base?*');
const month='2090-06', monthlyURL='/api/v1/admin/monthly-base/trainers/'+id+'/'+month;
async function selectedMonth(trainerId=id,selected=month){
 await p.waitForFunction(()=>!document.querySelector('#find button').disabled);
 await p.locator('#trainer').selectOption(trainerId);
 await p.locator('#month').fill(selected);
 await p.locator('#find button').click();
 await p.waitForFunction(({id,month})=>{
  const text=document.querySelector('#selected').textContent;
  return !document.querySelector('#find button').disabled&&text.includes(month)&&text.includes(id);
 },{id:trainerId,month:selected});
}
await selectedMonth();
checks.monthly_normal_entry=(await p.locator('#applied').textContent()).includes('7원 (일반 일정)');
stage='monthly-ack';
let monthlyPosts=0;
p.on('request',r=>{if(new URL(r.url()).pathname===monthlyURL&&r.method()==='POST')monthlyPosts++;});
let committed=false;
await p.route(cfg.origin+monthlyURL,async route=>{
 const response=await route.fetch();committed=response.status()===200;await route.abort('failed');
},{times:1});
const reason='가상 월별 지급 사유';
await p.locator('#amount').fill('0');await p.locator('#reason').fill(reason);
await p.locator('#submit').click();
await p.waitForFunction(()=>!document.querySelector('#requests button')?.disabled&&
 document.querySelector('#message').textContent.includes('결과를 확인할 수'));
await selectedMonth();
await p.locator('#amount').fill('8');await p.locator('#reason').fill(reason);
const deniedBefore=await p.locator('#submit').isDisabled();
await p.locator('#submit').evaluate(el=>el.click());
await p.reload();await selectedMonth();
await p.locator('#amount').fill('8');await p.locator('#reason').fill(reason);
const deniedAfter=await p.locator('#submit').isDisabled();
await p.locator('#submit').evaluate(el=>el.click());
const onlyRefs=await p.evaluate(()=>{
 const keys=Object.keys(sessionStorage).filter(k=>k.startsWith('monthly-base:'));
 return keys.length===1&&JSON.parse(sessionStorage.getItem(keys[0])).every(x=>
  Object.keys(x).sort().join(',')==='id,m,t');
});
await p.locator('#requests button').filter({hasText:'결과 조회'}).click();
await p.waitForFunction(()=>document.querySelector('#message').textContent.includes('저장 확인'));
checks.monthly_zero_ack_and_no_double=committed&&deniedBefore&&deniedAfter&&onlyRefs&&
 monthlyPosts===1&&await p.locator('#history li').count()===1&&
 (await p.locator('#applied').textContent()).includes('0원 (월별 지정)');
stage='monthly-release';
const normal=await api(base+'/base-schedule?basis_month='+month),active=normal.body.general_setting;
async function editNormal(won){
 const current=(await api(base+'/base-schedule?basis_month='+month)).body;
 const changed=await api(base+'/base-schedule/changes/'+active.change_id+'/edit',{
  operation_id:await p.evaluate(()=>crypto.randomUUID()),expected_base_ledger_version:current.base_ledger_version,
  expected_trainer_version:current.trainer_version,expected_change_revision:current.general_setting.revision,
  planned_amount_won:won});
 if(changed.status!==200)throw Error();
}
await editNormal('31');await selectedMonth();
checks.monthly_independent_amount=(await p.locator('#general').textContent()).includes('31원')&&
 (await p.locator('#applied').textContent()).includes('0원 (월별 지정)');
await p.locator('#kind').selectOption('release');
await p.locator('#reason').fill('가상 월별 지정 해제');await p.locator('#submit').click();
await p.waitForFunction(()=>document.querySelector('#message').textContent.includes('해제 완료'));
checks.monthly_release_to_latest=(await p.locator('#applied').textContent()).includes('31원 (일반 일정)')&&
 (await p.locator('#manual').textContent()).includes('미지정');
await editNormal('49');await selectedMonth();
checks.monthly_tracks_general_after_release=(await p.locator('#applied').textContent()).includes('49원 (일반 일정)')&&
 (await p.locator('#history li').first().textContent()).includes('0원 → 31원');
checks.monthly_mobile=await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth);

stage='monthly-preparation';
const prepared=await api('/admin/trainers',{operation_id:await p.evaluate(()=>crypto.randomUUID()),
 name:'준비근무 가상트레이너',phone:'example',home_branch_id:branch.body.id,
 rate_percent:0,fixed_amount_won:'0',base_salary_won:'700',base_salary_start_month:'2099-01'});
if(prepared.status!==201)throw Error();
const pt=prepared.body.trainer.id,pm='2090-02',ps='/admin/monthly-base/trainers/'+pt+'/';
await p.goto(cfg.origin+'/account');await p.locator('#monthly-base-link').click();
await selectedMonth(pt,pm);
const future=(await p.locator('#base-gate').textContent()).includes('준비 근무');
await p.locator('#amount').fill('120');await p.locator('#reason').fill('가상 준비 근무');
await p.locator('#submit').click();
await p.waitForFunction(()=>document.querySelector('#message').textContent.includes('지정 완료'));
checks.preparation_without_activity=future&&
 (await p.locator('#applied').textContent()).includes('120원 (월별 지정)')&&
 (await api(ps+pm)).body.base_input==='provided';
await p.locator('#kind').selectOption('release');
const missingReason=await p.locator('#submit').isDisabled();
await p.locator('#reason').fill('가상 지급액 재확인');await p.locator('#submit').click();
await p.waitForFunction(()=>document.querySelector('#message').textContent.includes('해제 완료'));
checks.release_no_general_requires_input=missingReason&&
 (await p.locator('#base-gate').textContent()).includes('현재 유효 실적이 없습니다')&&
 (await api(ps+pm)).body.base_input==='released_without_activity'&&
 (await p.locator('#applied').textContent()).includes('미지정')&&
 (await p.locator('#history li').first().textContent()).includes('120원 → 미지정');
await p.locator('#amount').fill('0');await p.locator('#reason').fill('가상 무지급 확인');
await p.locator('#submit').click();
await p.waitForFunction(()=>document.querySelector('#message').textContent.includes('지정 완료'));
checks.reentered_zero_satisfies_base=(await p.locator('#base-gate').textContent())===''&&
 (await p.locator('#applied').textContent()).includes('0원 (월별 지정)')&&
 (await api(ps+pm)).body.base_input==='provided';
await selectedMonth(pt,'2011-12');
checks.unseen_past_no_eligibility=await p.locator('#change').isHidden()&&
 (await p.locator('#base-gate').textContent()).includes('정산 필요 근거가 없습니다')&&
 (await api(ps+'2090-03')).body.manual_won===null;
if(Object.keys(checks).length!==required.length||!required.every(k=>checks[k]===true))throw Error();
fs.writeFileSync(path.join(R,'browser-results.json'),JSON.stringify({checks,browser:browser.version()}));
}catch(error){stage=(stage+'-'+(['Error','TypeError','TimeoutError'].includes(error.name)?error.name.toLowerCase():'error')).slice(0,64);
process.stderr.write('WORKFORCE_BROWSER_FAILED stage='+stage+'\nWORKFORCE_DIAGNOSTIC='+JSON.stringify(checks)+'\n');process.exitCode=1;}
finally{for(const release of releases)release();if(browser)await browser.close();}})();
