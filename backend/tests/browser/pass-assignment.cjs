 'use strict';
const fs=require('fs'),path=require('path'),R=process.env.Y3_BROWSER_RUN;
const checks={},required=JSON.parse(fs.readFileSync(path.join(R,'required-checks.json')));
let stage='start',geometry=null;
(async()=>{let browser;const releases=[];try{
const {chromium}=require(path.join(R,'playwright-core'));
const cfg=JSON.parse(fs.readFileSync(path.join(R,'input.json')));
browser=await chromium.launch({executablePath:path.join(R,'browser-binaries/chrome'),headless:true,
chromiumSandbox:true,args:['--no-proxy-server','--disable-background-networking']});
const context=await browser.newContext({ignoreHTTPSErrors:false}),p=await context.newPage();
async function signin(client=p,login='master.test',password=cfg.masterPassword){
 await client.goto(cfg.origin+'/login');await client.locator('#identifier').fill(login);
 await client.locator('#password').fill(password);
 const response=client.waitForResponse(r=>r.url().endsWith('/auth/login'));
 await client.locator('#password-form button').click();if((await response).status()!==204)throw Error();
 await client.locator('#members-link').waitFor();
}
async function api(route,body,client=p){return client.evaluate(async({route,body})=>{
 const me=await(await fetch('/api/v1/auth/me')).json();let headers={'X-Y3-Expected-Actor':me.account_id};
 if(body){const c=await(await fetch('/api/v1/auth/csrf',{headers:{'X-Y3-Client':'browser'}})).json();
 headers={...headers,'Content-Type':'application/json','X-CSRF-Token':c.csrf_token};}
 const r=await fetch('/api/v1'+route,{method:body?'POST':'GET',headers,...(body?{body:JSON.stringify(body)}:{})});
 return {status:r.status,body:r.status===204?{}:await r.json()};},{route,body});}
const uuid=()=>p.evaluate(()=>crypto.randomUUID());
async function branch(code){const r=await api('/admin/branches',{code,name:'가상 '+code});if(r.status!==201)throw Error();return r.body.id;}
const originalMemberName='가상 교체 회원';
async function choose(page,memberName,pass,trainer){
 await page.locator('#members button').filter({hasText:memberName}).click();
 await page.locator('#assignment-passes button').filter({hasText:pass}).click();
 await page.locator('#assignment-trainer option[value="'+trainer+'"]').waitFor({state:'attached'});
 await page.locator('#assignment-trainer').selectOption(trainer);
 await page.waitForFunction(()=>!document.querySelector('#assignment-save').disabled);
}
async function changed(page){await page.waitForFunction(()=>document.querySelector('#message').textContent.includes('담당 Trainer를 변경했습니다.'));}
stage='login';await signin();checks.trusted_https=await p.evaluate(()=>isSecureContext);
checks.member_menu=await p.locator('#members-link').getAttribute('href')==='/members';
stage='setup';const a=await branch('ASSIGN-A'),b=await branch('ASSIGN-B');
async function trainer(name){const r=await api('/admin/trainers',{operation_id:await uuid(),name,phone:'가상',home_branch_id:a,
 rate_percent:0,fixed_amount_won:'0',base_salary_won:'0',base_salary_start_month:'2020-01'});if(r.status!==201)throw Error();return r.body.trainer.id;}
const original=await trainer('가상 최초 담당'),next=await trainer('가상 새 담당');
const m=await api('/admin/members',{operation_id:await uuid(),name:'가상 교체 회원',phone:'01020000000',home_branch_id:a});if(m.status!==200)throw Error();
const member=m.body.current_member.id;
const product=await api('/admin/products',{operation_id:await uuid(),name:'X'.repeat(200),price_won:'0',session_count:'5',payment_type:'RATE',is_service:false});if(product.status!==200)throw Error();
const issued=await api('/admin/passes',{operation_id:await uuid(),issued_branch_id:b,expected_branch_version:1,
 member_id:member,expected_member_version:1,trainer_id:original,expected_trainer_version:1,
 product_id:product.body.current_product.id,expected_product_version:1});if(issued.status!==200)throw Error();
const pass=issued.body.pass_record.id,routePath='/admin/members/'+member+'/passes/'+pass;
const write='**/api/v1'+routePath+'/trainer';
await p.locator('#members-link').click();
stage='late-candidates';let held,release,finished;
const entered=new Promise(r=>held=r),gate=new Promise(r=>release=r);
const fulfilled=new Promise(r=>finished=r);releases.push(release);
const candidates='**/api/v1/admin/members/'+member+'/assignment-trainers?*';
const delivered=p.waitForResponse(r=>r.request().method()==='GET'&&
 r.url().includes('/admin/members/'+member+'/assignment-trainers?'));
await p.route(candidates,async route=>{
 stage='late-candidates-fetch';const response=await route.fetch();if(response.status()!==200)throw Error();
 stage='late-candidates-held';held();await gate;
 stage='late-candidates-fulfill';await route.fulfill({response});finished();
},{times:1});
await p.locator('#members button').filter({hasText:'가상 교체 회원'}).click();
await p.locator('#assignment-passes button').filter({hasText:pass}).click();await entered;
await p.locator('#refresh').click();await p.waitForFunction(()=>document.querySelector('#members').children.length===1);
release();await fulfilled;const lateResponse=await delivered;
if(lateResponse.status()!==200)throw Error();
stage='late-candidates-delivered';await p.unroute(candidates);await p.waitForLoadState('networkidle');
checks.late_candidates_do_not_restore_selection=lateResponse.status()===200&&await p.locator('#name').inputValue()===''&&await p.locator('#assignment-trainer option').count()===0&&await p.locator('#assignment-panel').isHidden();
stage='late-home-generation';let homeHeld,releaseHome,homeFinished,heldHomeRequest;
const homeEntered=new Promise(r=>homeHeld=r),homeGate=new Promise(r=>releaseHome=r);
const homeFulfilled=new Promise(r=>homeFinished=r);releases.push(releaseHome);
const homes='**/api/v1/admin/members/'+member+'/home-candidates?*';
await p.route(homes,async route=>{
 stage='late-home-fetch';heldHomeRequest=route.request();const response=await route.fetch();
 if(response.status()!==200)throw Error();stage='late-home-held';homeHeld();await homeGate;
 stage='late-home-fulfill';await route.fulfill({response});homeFinished();
},{times:1});
await p.locator('#members button').filter({hasText:'가상 교체 회원'}).click();await homeEntered;
await choose(p,originalMemberName,pass,next);
const currentAssignment=await p.locator('#assignment-selection').textContent();
const currentCandidates=await p.locator('#assignment-trainer option').count();
const homeDelivered=heldHomeRequest.response();releaseHome();await homeFulfilled;
const staleHome=await homeDelivered;if(!staleHome||staleHome.status()!==200)throw Error();
stage='late-home-delivered';await p.unroute(homes);await p.waitForLoadState('networkidle');
checks.late_home_keeps_new_assignment_selection=staleHome.status()===200&&
 currentAssignment.includes(pass)&&await p.locator('#assignment-selection').textContent()===currentAssignment&&
 await p.locator('#assignment-trainer').inputValue()===next&&
 await p.locator('#assignment-trainer option').count()===currentCandidates&&
 await p.locator('#assignment-save').isEnabled();
checks.member_pass_current_trainer=await p.locator('#assignment-selection').textContent().then(t=>t.includes(pass)&&t.includes('가상 최초 담당'));
checks.active_candidate_without_account=await p.locator('#assignment-trainer option[value="'+next+'"]').count()===1;
await p.setViewportSize({width:390,height:844});
checks.mobile_390_long_product=await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth);
stage='ack-recovery';let command,posts=0;
const postObserver=r=>{if(r.method()==='POST'&&r.url().endsWith(routePath+'/trainer'))posts++;};p.on('request',postObserver);
await p.route(write,async route=>{command=route.request().postDataJSON();const r=await route.fetch();if(r.status()!==200)throw Error();await route.abort('failed');});
await p.locator('#assignment-save').click();
await p.waitForFunction(()=>document.querySelector('#message').textContent.includes('같은 작업번호'));
await p.unroute(write);
checks.pending_clears_member_pii=await p.locator('#name').inputValue()===''&&await p.locator('#phone').inputValue()===''&&await p.locator('#members button').count()===0;
await p.locator('#reconcile').click();await changed(p);
checks.receipt_recovery_without_new_post=posts===1&&(await api(routePath)).body.pass_record.assignment.trainer_id===next;
checks.fresh_detail_and_pass=await p.locator('#name').inputValue()==='가상 교체 회원'&&await p.locator('#assignment-selection').textContent().then(t=>t.includes('가상 새 담당')&&t.includes('v2'));
checks.original_issue_unchanged=JSON.stringify((await api('/admin/pass-operations/'+issued.body.operation_id)).body)===JSON.stringify(issued.body);
p.off('request',postObserver);
stage='zero-expired-inactive';
let r=await api('/admin/pass-management/passes/'+pass+'/adjustments',{operation_id:await uuid(),expected_balance_version:1,expected_state_version:1,delta:'-5',reason:'가상 소진'});if(r.status!==200)throw Error();
r=await api('/admin/pass-management/passes/'+pass+'/expiration',{operation_id:await uuid(),expected_state_version:1,desired_expired:true,reason:'가상 만료'});if(r.status!==200)throw Error();
r=await api('/admin/members/'+member+'/deactivate',{operation_id:await uuid(),expected_member_version:1});if(r.status!==200)throw Error();
await p.locator('#refresh').click();await choose(p,originalMemberName,pass,original);
const reassignment=p.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith(routePath+'/trainer'));
await p.locator('#assignment-save').click();
stage='zero-expired-inactive-response';const saved=await reassignment;
if(saved.status()!==200)throw Error();const savedAssignment=(await saved.json()).current_assignment;
if(savedAssignment.version!==3||savedAssignment.trainer_id!==original)throw Error();
stage='zero-expired-inactive-detail';await changed(p);
await p.waitForFunction(()=>{const t=document.querySelector('#assignment-selection').textContent;
 return t.includes('가상 최초 담당')&&t.includes('v3');});
const after=(await api(routePath)).body.pass_record;
checks.zero_expired_inactive_member_allowed=after.remaining_sessions==='0'&&after.manual_expired&&after.assignment.trainer_id===original&&(await api('/admin/members/'+member)).body.active===false;
await p.locator('#assignment-trainer').selectOption(original);await p.locator('#assignment-save').click();
await p.waitForFunction(()=>document.querySelector('#message').textContent.includes('이미 같은 담당'));
checks.same_trainer_noop=(await api(routePath)).body.pass_record.assignment.version===3;
stage='ba-home-a-operator-b';
const issuedBA=await api('/admin/accounts',{login_id:'assign.branch',branch_id:a});if(issuedBA.status!==201)throw Error();
const baContext=await browser.newContext({ignoreHTTPSErrors:false}),ba=await baContext.newPage();
await ba.goto(issuedBA.body.setup_link);await ba.locator('#password').fill(cfg.branchPassword);
const complete=ba.waitForResponse(r=>r.url().endsWith('/auth/credentials/complete'));await ba.locator('#submit').click();if((await complete).status()!==204)throw Error();
const lookup=await api('/admin/operator-roles/lookup',{login_id:'assign.branch',branch_id:b});
r=await api('/admin/operator-roles/'+lookup.body.account_id+'/changes',{operation_id:await uuid(),expected_account_version:lookup.body.account_version,
 expected_operator_version:0,branch_id:b,desired_granted:true});if(r.status!==200)throw Error();
await signin(ba,'assign.branch',cfg.branchPassword);await ba.locator('#members-link').click();await choose(ba,originalMemberName,pass,next);
checks.home_ba_can_manage_other_issued_branch=await ba.locator('#assignment-panel').isVisible();
let baCommand,baPosts=0;const countBA=r=>{if(r.method()==='POST'&&r.url().endsWith(routePath+'/trainer'))baPosts++;};ba.on('request',countBA);
await ba.route(write,async route=>{baCommand=route.request().postDataJSON();const result=await route.fetch();if(result.status()!==200)throw Error();await route.abort('failed');});
await ba.locator('#assignment-save').click();await ba.waitForFunction(()=>document.querySelector('#message').textContent.includes('같은 작업번호'));await ba.unroute(write);
stage='home-move-removes-authority';
r=await api('/admin/members/'+member+'/home',{operation_id:await uuid(),expected_member_version:2,target_home_branch_id:b});if(r.status!==200)throw Error();
await ba.locator('#reconcile').click();await ba.waitForFunction(()=>document.querySelector('#message').textContent.includes('현재 권한으로 확인할 수 없습니다'));
checks.home_move_unknown_clears_pii=await ba.locator('#name').inputValue()===''&&await ba.locator('#phone').inputValue()===''&&await ba.locator('#members button').count()===0&&await ba.locator('#assignment-passes button').count()===0;
checks.home_move_uuid_retained=await ba.locator('#operation').textContent().then(t=>t.includes(baCommand.operation_id));
checks.explicit_same_uuid_only=baPosts===2;
await ba.locator('#assignment-uncertain').click();
await ba.waitForFunction(()=>document.querySelector('#message').textContent.includes('이전 담당 변경 결과는 불명'));
checks.unknown_ack_returns_current_allowed_list=await ba.locator('#members button').count()===1&&await ba.locator('#name').inputValue()===''&&await ba.locator('#assignment-panel').isHidden()&&await ba.locator('#operation').textContent().then(t=>t.includes(baCommand.operation_id))&&baPosts===2;
await ba.locator('#members button').click();await ba.waitForFunction(()=>document.querySelector('#selection').textContent.includes('v3'));
checks.operator_scope_does_not_manage_assignment=await ba.locator('#assignment-panel').isHidden()&&(await api(routePath,undefined,ba)).status===404&&(await api('/admin/pass-assignment-operations/'+baCommand.operation_id,undefined,ba)).status===404;
ba.off('request',countBA);
stage='assignment-stale-setup';
r=await api('/admin/members/'+member+'/home',{operation_id:await uuid(),
 expected_member_version:3,target_home_branch_id:a});if(r.status!==200)throw Error();
const newMemberName='가상 현재 교체 회원';
const second=await api('/admin/members',{operation_id:await uuid(),name:newMemberName,
 phone:'01020000001',home_branch_id:a});if(second.status!==200)throw Error();
const currentMemberId=second.body.current_member.id;
const secondPass=await api('/admin/passes',{operation_id:await uuid(),issued_branch_id:b,
 expected_branch_version:1,member_id:currentMemberId,expected_member_version:1,
 trainer_id:original,expected_trainer_version:1,product_id:product.body.current_product.id,
 expected_product_version:1});if(secondPass.status!==200)throw Error();
const currentPass=secondPass.body.pass_record.id;
await ba.locator('#refresh').click();
await ba.locator('#members button').filter({hasText:newMemberName}).waitFor();

async function holdOldGet(pattern){
 let receive,release;
 const routed=new Promise(resolve=>receive=resolve), finished=new Promise(resolve=>release=resolve);
 releases.push(release);
 await ba.route(pattern,async route=>{receive(route);await finished;},{times:1});
 return {routed,release};
}
async function deliverOldGet(held,route,response){
 const observed=route.request().response();
 await route.fulfill({response});held.release();
 const delivered=await observed;
 await ba.waitForLoadState('networkidle');
 return delivered;
}

stage='assignment-old-detail-200';
const detailHold=await holdOldGet('**/api/v1'+routePath);
const oldCandidatesPath='/admin/members/'+member+'/assignment-trainers?';
let oldCandidateRequests=0;
const countOldCandidates=req=>{
 if(req.method()==='GET'&&req.url().includes(oldCandidatesPath))oldCandidateRequests++;
};
ba.on('request',countOldCandidates);
await ba.locator('#members button').filter({hasText:originalMemberName}).click();
await ba.locator('#assignment-passes button').filter({hasText:pass}).click();
const oldDetailRoute=await detailHold.routed;
const oldDetail=await oldDetailRoute.fetch();
if(oldDetail.status()!==200)throw Error();
await choose(ba,newMemberName,currentPass,next);
const currentDetail=await ba.locator('#assignment-selection').textContent();
const deliveredDetail=await deliverOldGet(detailHold,oldDetailRoute,oldDetail);
ba.off('request',countOldCandidates);
checks.stale_assignment_detail_does_not_fetch_candidates=deliveredDetail?.status()===200&&
 oldCandidateRequests===0&&currentDetail.includes(currentPass)&&
 await ba.locator('#assignment-selection').textContent()===currentDetail&&
 await ba.locator('#assignment-trainer').inputValue()===next&&
 await ba.locator('#assignment-save').isEnabled();

stage='assignment-old-candidates-404';
const candidateHold=await holdOldGet('**/api/v1'+oldCandidatesPath+'*');
await ba.locator('#members button').filter({hasText:originalMemberName}).click();
await ba.locator('#assignment-passes button').filter({hasText:pass}).click();
const oldCandidateRoute=await candidateHold.routed;
r=await api('/admin/members/'+member+'/home',{operation_id:await uuid(),
 expected_member_version:4,target_home_branch_id:b});if(r.status!==200)throw Error();
const oldCandidates=await oldCandidateRoute.fetch();
if(oldCandidates.status()!==404)throw Error();
await choose(ba,newMemberName,currentPass,next);
const supportCandidate=ba.locator('#support-trainer option[value="'+next+'"]');
await supportCandidate.waitFor({state:'attached'});
await ba.locator('#support-trainer').selectOption(next);
await ba.waitForFunction(()=>!document.querySelector('#support-grant').disabled);
const currentAssignmentText=await ba.locator('#assignment-selection').textContent();
const currentSupportText=await ba.locator('#support-selection').textContent();
const deliveredCandidates=await deliverOldGet(candidateHold,oldCandidateRoute,oldCandidates);
checks.stale_assignment_candidates_404_keeps_current_member_panels=deliveredCandidates?.status()===404&&
 await ba.locator('#name').inputValue()===newMemberName&&
 await ba.locator('#phone').inputValue()==='01020000001'&&
 currentAssignmentText.includes(currentPass)&&
 await ba.locator('#assignment-selection').textContent()===currentAssignmentText&&
 await ba.locator('#assignment-trainer').inputValue()===next&&await ba.locator('#assignment-save').isEnabled()&&
 currentSupportText.includes(next)&&await ba.locator('#support-selection').textContent()===currentSupportText&&
 await ba.locator('#support-trainer').inputValue()===next&&await ba.locator('#support-grant').isEnabled();
await baContext.close();
for(const key of required)if(checks[key]!==true)throw Error();
fs.writeFileSync(path.join(R,'browser-results.json'),JSON.stringify({checks,browser:browser.version()}));
}catch{console.error('WORKFORCE_BROWSER_FAILED stage='+stage);console.error('WORKFORCE_DIAGNOSTIC='+JSON.stringify(checks));process.exitCode=1;}
finally{for(const release of releases)release();if(browser)await browser.close();}})();
