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
async function choose(page,trainer){
 await page.locator('#members button').filter({hasText:'가상 지원 회원'}).click();
 await page.locator('#support-trainer option[value="'+trainer+'"]').waitFor({state:'attached'});
 await page.locator('#support-trainer').selectOption(trainer);
 await page.waitForFunction(()=>!document.querySelector('#support-grant').disabled);
}
async function saved(page,granted,version){await page.waitForFunction(({granted,version})=>{
 const s=document.querySelector('#support-selection').textContent,m=document.querySelector('#message').textContent;
 return s.includes('v'+version)&&m.includes(granted?'개별 지원을 지정했습니다.':'개별 지원을 해제했습니다.');},{granted,version});}
stage='login';await signin();checks.trusted_https=await p.evaluate(()=>isSecureContext);
checks.member_menu=await p.locator('#members-link').getAttribute('href')==='/members';
const a=await branch('SUPPORT-A'),b=await branch('SUPPORT-B');
const tr=await api('/admin/trainers',{operation_id:await uuid(),name:'X'.repeat(200),phone:'가상',home_branch_id:b,
 rate_percent:0,fixed_amount_won:'0',base_salary_won:'0',base_salary_start_month:'2020-01'});if(tr.status!==201)throw Error();
const trainer=tr.body.trainer.id;
const m=await api('/admin/members',{operation_id:await uuid(),name:'가상 지원 회원',phone:'01020000000',home_branch_id:a});if(m.status!==200)throw Error();
const member=m.body.current_member.id,base='/admin/members/'+member,support=base+'/supports/'+trainer;
await p.locator('#members-link').click();
stage='late-list404';let entered,release,finished,heldRequest;
const held=new Promise(r=>entered=r),gate=new Promise(r=>release=r),done=new Promise(r=>finished=r);releases.push(release);
const listing='**/api/v1'+base+'/supports?*';
await p.route(listing,async route=>{heldRequest=route.request();const response=await route.fetch();if(response.status()!==200)throw Error();
 entered();await gate;await route.fulfill({status:404,contentType:'application/json',body:JSON.stringify({detail:'not_found'})});finished();},{times:1});
await p.locator('#members button').filter({hasText:'가상 지원 회원'}).click();await held;
await choose(p,trainer);const current=await p.locator('#support-selection').textContent();
const delivered=heldRequest.response();release();await done;const stale=await delivered;
if(!stale||stale.status()!==404)throw Error();await p.unroute(listing);await p.waitForLoadState('networkidle');
checks.stale_support404_keeps_current_selection=stale.status()===404&&current.includes('v0')&&await p.locator('#support-selection').textContent()===current&&await p.locator('#support-grant').isEnabled();
checks.minimum_candidate_no_login_required=await p.locator('#support-trainer option[value="'+trainer+'"]').count()===1;
await p.setViewportSize({width:390,height:844});checks.mobile_390_long_trainer=await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth);
stage='grant-ack-loss';const write='**/api/v1'+support;let command,posts=0;
const count=r=>{if(r.method()==='POST'&&r.url().endsWith(support))posts++;};p.on('request',count);
await p.route(write,async route=>{command=route.request().postDataJSON();const r=await route.fetch();if(r.status()!==200)throw Error();await route.abort('failed');});
await p.locator('#support-grant').click();await p.waitForFunction(()=>document.querySelector('#message').textContent.includes('같은 작업번호'));await p.unroute(write);
checks.pending_clears_member_pii=await p.locator('#name').inputValue()===''&&await p.locator('#phone').inputValue()===''&&await p.locator('#members button').count()===0;
await p.locator('#reconcile').click();await saved(p,true,1);
checks.receipt_recovery_without_new_post=posts===1&&(await api(support)).body.entry.support.granted;
checks.grant_exact_cas=command.expected_support_version===0&&command.expected_member_version===1&&command.expected_trainer_version===1;
p.off('request',count);
stage='release-regrant';let response=p.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith(support));
await p.locator('#support-release').click();if((await response).status()!==200)throw Error();await saved(p,false,2);
checks.release_same_pair=(await api(support)).body.entry.support.version===2;
response=p.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith(support));
await p.locator('#support-grant').click();if((await response).status()!==200)throw Error();await saved(p,true,3);
const old=(await api('/admin/member-support-operations/'+command.operation_id)).body;
checks.regrant_preserves_committed_history=old.committed_support.version===1&&old.current_support.version===3&&old.committed_support.granted&&old.current_support.granted;
stage='inactive-member-release';const off=await api(base+'/deactivate',{operation_id:await uuid(),expected_member_version:1});if(off.status!==200)throw Error();
await p.locator('#refresh').click();await p.locator('#members button').filter({hasText:'가상 지원 회원'}).click();
await p.locator('#support-list button').click();await p.waitForFunction(()=>!document.querySelector('#support-release').disabled);
checks.inactive_member_grant_disabled_release_enabled=await p.locator('#support-grant').isDisabled()&&await p.locator('#support-release').isEnabled();
response=p.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith(support));
await p.locator('#support-release').click();if((await response).status()!==200)throw Error();await saved(p,false,4);
checks.inactive_member_actual_release=!(await api(support)).body.entry.support.granted;
stage='ba-home-a-operator-b';const issued=await api('/admin/accounts',{login_id:'support.branch',branch_id:a});if(issued.status!==201)throw Error();
const baContext=await browser.newContext({ignoreHTTPSErrors:false}),ba=await baContext.newPage();
await ba.goto(issued.body.setup_link);await ba.locator('#password').fill(cfg.branchPassword);
const complete=ba.waitForResponse(r=>r.url().endsWith('/auth/credentials/complete'));await ba.locator('#submit').click();if((await complete).status()!==204)throw Error();
const lookup=await api('/admin/operator-roles/lookup',{login_id:'support.branch',branch_id:b});
const grant=await api('/admin/operator-roles/'+lookup.body.account_id+'/changes',{operation_id:await uuid(),expected_account_version:lookup.body.account_version,
 expected_operator_version:0,branch_id:b,desired_granted:true});if(grant.status!==200)throw Error();
await signin(ba,'support.branch',cfg.branchPassword);await ba.locator('#members-link').click();
await ba.locator('#members button').click();await ba.locator('#support-list button').click();
await ba.waitForFunction(()=>!document.querySelector('#support-release').disabled);
checks.current_home_ba_can_release=await ba.locator('#support-panel').isVisible();
let baPosts=0,baCommand;const countBA=r=>{if(r.method()==='POST'&&r.url().endsWith(support))baPosts++;};ba.on('request',countBA);
await ba.route(write,async route=>{baCommand=route.request().postDataJSON();const r=await route.fetch();if(r.status()!==200)throw Error();await route.abort('failed');});
await ba.locator('#support-release').click();await ba.waitForFunction(()=>document.querySelector('#message').textContent.includes('같은 작업번호'));await ba.unroute(write);
const moved=await api(base+'/home',{operation_id:await uuid(),expected_member_version:2,target_home_branch_id:b});if(moved.status!==200)throw Error();
await ba.locator('#reconcile').click();await ba.waitForFunction(()=>document.querySelector('#message').textContent.includes('현재 권한으로 확인할 수 없습니다'));
checks.home_move_receipt_unknown_clears_pii=await ba.locator('#name').inputValue()===''&&await ba.locator('#phone').inputValue()===''&&await ba.locator('#support-list button').count()===0&&await ba.locator('#operation').textContent().then(t=>t.includes(baCommand.operation_id));
await ba.locator('#support-uncertain').click();await ba.waitForFunction(()=>document.querySelector('#message').textContent.includes('이전 지원 변경 결과는 불명'));
checks.unknown_ack_current_list_no_new_post=baPosts===2&&await ba.locator('#members button').count()===1&&await ba.locator('#support-panel').isHidden();
await ba.locator('#members button').click();await ba.waitForFunction(()=>document.querySelector('#selection').textContent.includes('v3'));
checks.operator_does_not_manage_support=await ba.locator('#support-panel').isHidden()&&(await api(support,undefined,ba)).status===404;
ba.off('request',countBA);
stage='old-home404-new-member';
const returned=await api(base+'/home',{operation_id:await uuid(),expected_member_version:3,target_home_branch_id:a});if(returned.status!==200)throw Error();
const second=await api('/admin/members',{operation_id:await uuid(),name:'가상 현재 지원 회원',phone:'01020000001',home_branch_id:a});if(second.status!==200)throw Error();
const secondMember=second.body.current_member.id,newSupport='/admin/members/'+secondMember+'/supports/'+trainer;
await ba.locator('#refresh').click();await ba.waitForFunction(()=>document.querySelector('#members').children.length===2);
let homeEntered,fetchHome,homeReady,releaseHome,homeFinished,oldHomeRequest;
const homeHeld=new Promise(r=>homeEntered=r),fetchGate=new Promise(r=>fetchHome=r);
const actual404=new Promise(r=>homeReady=r),deliverGate=new Promise(r=>releaseHome=r);
const homeDone=new Promise(r=>homeFinished=r);releases.push(fetchHome,releaseHome);
const oldHomes='**/api/v1'+base+'/home-candidates?*';
await ba.route(oldHomes,async route=>{
 stage='old-home-held';oldHomeRequest=route.request();homeEntered();await fetchGate;
 const result=await route.fetch();if(result.status()!==404)throw Error();
 stage='old-home-actual404';homeReady();await deliverGate;
 await route.fulfill({response:result});homeFinished();
},{times:1});
await ba.locator('#members button').filter({hasText:'가상 지원 회원'}).click();await homeHeld;
const movedAgain=await api(base+'/home',{operation_id:await uuid(),expected_member_version:4,target_home_branch_id:b});if(movedAgain.status!==200)throw Error();
fetchHome();await actual404;
await ba.locator('#members button').filter({hasText:'가상 현재 지원 회원'}).click();
await ba.locator('#support-trainer option[value="'+trainer+'"]').waitFor({state:'attached'});
await ba.locator('#support-trainer').selectOption(trainer);
await ba.waitForFunction(()=>!document.querySelector('#support-grant').disabled);
const currentSupport=await ba.locator('#support-selection').textContent();
const deliveredHome=oldHomeRequest.response();releaseHome();await homeDone;
const lateHome=await deliveredHome;if(!lateHome||lateHome.status()!==404)throw Error();
await ba.unroute(oldHomes);await ba.waitForLoadState('networkidle');
const kept=await ba.locator('#name').inputValue()==='가상 현재 지원 회원'&&
 await ba.locator('#phone').inputValue()==='01020000001'&&
 await ba.locator('#support-selection').textContent()===currentSupport&&currentSupport.includes('v0')&&
 await ba.locator('#support-trainer').inputValue()===trainer&&await ba.locator('#support-grant').isEnabled();
stage='old-home404-kept-selection';if(!kept)throw Error();
const latestResponse=ba.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith(newSupport));
stage='old-home404-current-member-click';await ba.locator('#support-grant').click();
stage='old-home404-current-member-http';const latest=await latestResponse;
stage='old-home404-current-member-status';if(latest.status()!==200)throw Error();
const latestCommand=latest.request().postDataJSON();const latestBody=await latest.json();
stage='old-home404-current-member-ui';await saved(ba,true,1);
checks.old_home_actual404_keeps_current_member_support_and_submit=lateHome.status()===404&&kept&&
 latestCommand.expected_member_version===1&&latestCommand.expected_support_version===0&&
 latestCommand.operation_id!==baCommand.operation_id&&latestBody.current_support.member_id===secondMember&&
 latestBody.current_support.trainer_id===trainer&&latestBody.current_support.granted===true;
await baContext.close();

stage='trainer-members-setup';
const visible=await api('/admin/members',{operation_id:await uuid(),name:'가상 다음 지원 회원',
 phone:'01020000002',home_branch_id:a});
if(visible.status!==200)throw Error();
const thirdId=visible.body.current_member.id;
const extraSupport=await api('/admin/members/'+thirdId+'/supports/'+trainer,{operation_id:await uuid(),
 expected_support_version:0,expected_member_version:1,expected_trainer_version:1,desired_granted:true});
if(extraSupport.status!==200)throw Error();
const invite=await api('/admin/trainers/'+trainer+'/login-account',{operation_id:await uuid(),
 login_id:'support.trainer'});
if(invite.status!==201)throw Error();
const trainerContext=await browser.newContext({ignoreHTTPSErrors:false,viewport:{width:390,height:844}}),
 trPage=await trainerContext.newPage();
await trPage.goto(invite.body.setup_link);await trPage.locator('#new-password').fill(cfg.branchPassword);
const completion=trPage.waitForResponse(r=>r.request().method()==='POST'&&
 r.url().endsWith('/auth/trainer-credentials/complete'));
await trPage.locator('#trainer-setup button').click();if((await completion).status()!==204)throw Error();
stage='trainer-members-account';
await trPage.goto(cfg.origin+'/login');await trPage.locator('#identifier').fill('support.trainer');
await trPage.locator('#password').fill(cfg.branchPassword);
const login=trPage.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/auth/login'));
await trPage.locator('#password-form button').click();
if((await login).status()!==204)throw Error();
await trPage.waitForURL('**/account');
await trPage.locator('#trainer-members-link').click();await trPage.waitForURL('**/trainer-members');
const viewList=trPage.locator('#trainer-member-list button'),search=trPage.locator('#trainer-member-query');
const summary=trPage.locator('#trainer-member-detail'),phone=trPage.locator('#trainer-member-phone');
const membersPath='/api/v1/trainer/members',searchPath=membersPath+'/search';
const currentVisible=()=>viewList.getByText('가상 현재 지원 회원',{exact:true});
const nextVisible=()=>viewList.getByText('가상 다음 지원 회원',{exact:true});
await currentVisible().waitFor();await nextVisible().waitFor();
checks.trainer_visibility_account_and_mobile=await viewList.count()===2&&
 await trPage.evaluate(()=>isSecureContext&&document.documentElement.scrollWidth<=innerWidth)&&
 await summary.isHidden()&&await viewList.filter({hasText:'01020000002'}).count()===1;

stage='trainer-members-search';
await search.fill('01020000001');
const searched=trPage.waitForResponse(r=>r.url().endsWith(searchPath)&&r.request().method()==='POST');
await trPage.locator('#trainer-member-submit').click();
const found=await searched,foundBody=await found.json();
await currentVisible().waitFor();
checks.trainer_search_pii_stays_in_post_body=found.status()===200&&
 found.headers()['cache-control']==='no-store'&&!found.url().includes('01020000001')&&
 found.request().postDataJSON().query==='01020000001'&&foundBody.total===1&&
 Object.keys(foundBody.items[0]).sort().join(',')==='id,name,phone'&&await viewList.count()===1;
await search.fill('');await trPage.locator('#trainer-member-submit').click();await nextVisible().waitFor();

stage='trainer-members-hold-previous-detail';
const previousPath=membersPath+'/'+secondMember;
const isPrevious=request=>request.method()==='GET'&&request.url().endsWith(previousPath);
let routeEntered,releaseDetail;
const routeReady=new Promise(resolve=>routeEntered=resolve);
const detailGate=new Promise(resolve=>releaseDetail=resolve);releases.push(releaseDetail);
await trPage.route('**'+previousPath,async route=>{
 if(!isPrevious(route.request())){await route.fallback();return;}
 routeEntered(route);await detailGate;
},{times:1});
const earlier=trPage.waitForRequest(isPrevious);
await currentVisible().click();
const earlierRequest=await earlier;
const heldDetail=await routeReady;
if(heldDetail.request()!==earlierRequest)throw Error();
const actualPrevious=await heldDetail.fetch();
if(actualPrevious.status()!==200||(await actualPrevious.json()).id!==secondMember)throw Error();
await nextVisible().click();
await trPage.waitForFunction(()=>document.querySelector('#trainer-member-phone').textContent==='01020000002');
const dormant=await api('/admin/members/'+secondMember+'/deactivate',{
 operation_id:await uuid(),expected_member_version:1});
if(dormant.status!==200)throw Error();
stage='trainer-members-deliver-previous-detail';
const oldDelivered=earlierRequest.response();
await heldDetail.fulfill({response:actualPrevious});releaseDetail();
const delayed=await oldDelivered;
await trPage.waitForLoadState('networkidle');
checks.trainer_late_detail_keeps_selected_phone=delayed?.status()===200&&
 (await delayed.json()).id===secondMember&&await phone.textContent()==='01020000002'&&
 await trPage.locator('#trainer-member-name').textContent()==='가상 다음 지원 회원';
stage='trainer-members-inactive-and-filter';
await trPage.locator('#trainer-member-refresh').click();await nextVisible().waitFor();
const denied=await api('/trainer/members/'+secondMember,undefined,trPage);
checks.trainer_inactive_relation_hides_personal_data=denied.status===404&&
 JSON.stringify(denied.body)===JSON.stringify({detail:'not_found'})&&await viewList.count()===1;
await trPage.locator('#trainer-member-exclude-zero').check();
await trPage.getByText('조회할 회원이 없습니다.',{exact:true}).waitFor();
checks.trainer_remaining_filter_is_optional=await viewList.count()===0&&await summary.isHidden();
stage='training-issued-pass';
const otherTrainer=await api('/admin/trainers',{operation_id:await uuid(),name:'가상 별도 담당',
 phone:'가상',home_branch_id:b,rate_percent:0,fixed_amount_won:'0',
 base_salary_won:'0',base_salary_start_month:'2020-01'});
const product=await api('/admin/products',{operation_id:await uuid(),name:'가상 등록용 이용권',
 price_won:'120001',session_count:'5',payment_type:'RATE',is_service:false});
if(otherTrainer.status!==201||product.status!==200)throw Error();
const issuedPass=await api('/admin/passes',{operation_id:await uuid(),issued_branch_id:b,
 expected_branch_version:1,member_id:thirdId,expected_member_version:1,
 trainer_id:otherTrainer.body.trainer.id,expected_trainer_version:1,
 product_id:product.body.current_product.id,expected_product_version:product.body.current_product.version});
if(issuedPass.status!==200)throw Error();
const issuedAt=new Date(issuedPass.body.pass_record.issued_at);
const dateParts=new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Seoul',year:'numeric',month:'2-digit',
 day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).formatToParts(issuedAt);
const parts=Object.fromEntries(dateParts.map(part=>[part.type,part.value]));
const dayValue=[parts.year,parts.month,parts.day].join('-');
const slotValue=parts.hour+':'+(Number(parts.minute)<30?'00':'30');
await trPage.locator('#trainer-member-exclude-zero').uncheck();await nextVisible().waitFor();
await nextVisible().click();await trPage.waitForFunction(()=>document.querySelector('#trainer-member-code').textContent);
const rememberedCode=await trPage.locator('#trainer-member-code').textContent();

stage='training-normal-timing';
const trainingPath='/api/v1/trainer/training', trainingAck=trPage.locator('#trainer-member-training-message');
const choice=trPage.locator('#trainer-member-training-order'),saveTraining=trPage.locator('#trainer-member-training-save');
const isTraining=request=>request.method()==='POST'&&request.url().endsWith(trainingPath);
async function fillTraining(branchId){
 await trPage.locator('#trainer-member-training-branch').selectOption(branchId);
 await trPage.locator('#trainer-member-training-day').fill(dayValue);
 await trPage.locator('#trainer-member-training-start').selectOption(slotValue);
}
async function timingPreview(){
 if(!await choice.isHidden())throw Error();
 const response=trPage.waitForResponse(r=>isTraining(r.request()));
 await saveTraining.click();const actual=await response;
 const result=await actual.json();
 if(actual.status()!==200||result.status!=='order_required')throw Error();
 const issuedAfter=result.options.filter(option=>option.allowed&&option.after.some(
  ([kind,at])=>kind==='pass_issued'&&at.split(' ')[0]===parts.hour+':'+parts.minute));
 if(issuedAfter.length!==1)throw Error();
 const key=issuedAfter[0].key;
 await choice.waitFor();
 const option=choice.locator('option[value="'+key+'"]');
 await option.waitFor({state:'attached'});
 if(await choice.inputValue()!==''||await option.isDisabled()||
    !(await option.textContent()).includes('이용권 발급 후'))throw Error();
 await choice.selectOption(key);
 return actual.request().postDataJSON();
}
await trPage.locator('#trainer-member-training-open').click();await fillTraining(b);
const firstTraining=await timingPreview();
checks.training_browser_requires_order_in_actual_slot=rememberedCode===thirdId&&
 firstTraining.start===slotValue&&firstTraining.day===dayValue&&firstTraining.timing_choice===null&&
 await trPage.evaluate(()=>document.documentElement.scrollWidth<=innerWidth);

stage='training-normal-ack-loss';
let normalPosts=0,postedChoice=false,verified=false;
const countTraining=request=>{if(isTraining(request))normalPosts++;};
trPage.on('request',countTraining);
const failAck=async route=>{
 postedChoice=!!route.request().postDataJSON().timing_choice;
 const response=await route.fetch(),body=await response.json();
 verified=response.status()===200&&body.status==='recorded'&&
  Object.keys(body.receipt).sort().join(',')==='id,performed_branch,slot_start'&&
  body.receipt.id===firstTraining.operation_id;
 await route.abort('failed');
};
await trPage.route('**'+trainingPath,failAck,{times:1});
await saveTraining.click();
await trPage.waitForFunction(()=>document.querySelector('#trainer-member-training-message').textContent.includes('등록 결과를 확인할 수 없습니다'));
await trPage.locator('#trainer-member-training-check').click();
await trPage.waitForFunction(()=>document.querySelector('#trainer-member-training-message').textContent.includes('이전 PT 진행 내역이 등록되었습니다'));
checks.training_browser_recovers_real_committed_ack_without_replay=postedChoice&&verified&&
 normalPosts===1&&await trainingAck.isVisible();
trPage.off('request',countTraining);

stage='training-p2-visible-code-and-no-contact';
const oldMembership='/admin/members/'+thirdId+'/supports/'+trainer;
const releaseCurrent=await api(oldMembership,{operation_id:await uuid(),expected_support_version:1,
 expected_member_version:1,desired_granted:false});
if(releaseCurrent.status!==200)throw Error();
await trPage.locator('#trainer-member-refresh').click();
await trPage.getByText('조회할 회원이 없습니다.',{exact:true}).waitFor();
const deniedAfter=await api('/trainer/members/'+rememberedCode,undefined,trPage);
await trPage.locator('#trainer-member-training-past').click();
await trPage.locator('#trainer-member-training-code').fill(rememberedCode);
await fillTraining(a);await timingPreview();
const pastSave=trPage.waitForResponse(r=>isTraining(r.request()));
await saveTraining.click();const past=await pastSave;
await trPage.waitForFunction(()=>document.querySelector('#trainer-member-training-message').textContent.includes('PT 진행 내역을 등록했습니다'));
checks.training_browser_p2_uses_existing_code_without_pii=deniedAfter.status===404&&
 await viewList.count()===0&&await summary.isHidden()&&past.status()===200&&
 (await past.json()).status==='recorded';

async function sameSlot(expected){
 await trPage.locator('#trainer-member-training-past').click();
 await trPage.locator('#trainer-member-training-code').fill(rememberedCode);
 await fillTraining(a);
 const response=trPage.waitForResponse(r=>isTraining(r.request()));
 await saveTraining.click();const actual=await response,result=await actual.json();
 if(actual.status()!==200||result.status!=='separate_confirmation_required'||
    result.existing_count!==expected||!result.latest_recorded_at.endsWith('+09:00')||
    Object.keys(result).sort().join(',')!=='confirmation,existing_count,latest_recorded_at,status')throw Error();
 const confirm=trPage.locator('#trainer-member-training-confirm');
 await confirm.waitFor();
 const prior=await trPage.locator('#trainer-member-training-prior').textContent();
 if(await confirm.isChecked()||!prior.includes(expected+'건')||!prior.includes('최근 저장')||
    !prior.includes('한국 시간'))throw Error();
 return confirm;
}
stage='training-separate-confirmation';
await sameSlot(1);
await trPage.locator('#trainer-member-training-cancel').click();
await trPage.getByText('추가 등록을 취소했습니다.',{exact:true}).waitFor();
const confirmed=await sameSlot(1);
await confirmed.check();await timingPreview();
const separateSave=trPage.waitForResponse(r=>isTraining(r.request()));
await saveTraining.click();const separateResponse=await separateSave;
await trPage.waitForFunction(()=>document.querySelector('#trainer-member-training-message').textContent.includes('PT 진행 내역을 등록했습니다'));
checks.training_browser_separate_confirmation_cancels_then_commits=separateResponse.status()===200&&
 (await separateResponse.json()).status==='recorded'&&!!separateResponse.request().postDataJSON().separate_confirmation;
stage='training-close-unresolved-after-reload';
const nextSeparate=await sameSlot(2);
await nextSeparate.check();await timingPreview();
let delayedPayload;
const heldBeforeAdmission=async route=>{
 delayedPayload=route.request().postDataJSON();
 await route.abort('failed');
};
await trPage.route('**'+trainingPath,heldBeforeAdmission,{times:1});
await saveTraining.click();
await trPage.waitForFunction(()=>document.querySelector('#trainer-member-training-message')
 .textContent.includes('등록 결과를 확인할 수 없습니다'));
if(!delayedPayload?.timing_choice)throw Error();
await trPage.reload();
await trPage.getByText('조회할 회원이 없습니다.',{exact:true}).waitFor();
const openReceipt=trPage.locator('#trainer-member-training-check');
const closeReceipt=trPage.locator('#trainer-member-training-close');
await openReceipt.click();await closeReceipt.waitFor();
const closeResponse=trPage.waitForResponse(r=>r.request().method()==='POST'&&
 r.url().endsWith('/receipts/'+delayedPayload.operation_id+'/close'));
await closeReceipt.click();const closedBeforeArrival=await closeResponse;
const later=await api('/trainer/training',delayedPayload,trPage);
await openReceipt.waitFor({state:'hidden'});
checks.training_browser_close_after_reload_blocks_late_original=closedBeforeArrival.status()===200&&
 (await closedBeforeArrival.json()).status==='closed'&&later.status===410&&
 later.body.detail==='operation_closed'&&await closeReceipt.isHidden();

stage='support-pay-entry';
const supportId=(await past.json()).receipt.id,payMonth=dayValue.slice(0,7);
const payBase='/admin/support-pay/trainers/'+trainer+'/sessions';
await p.goto(cfg.origin+'/account');await p.locator('#support-pay-link').click();
async function selectPay(id){
 await p.locator('#trainer option[value="'+trainer+'"]').waitFor({state:'attached'});
 await p.locator('#trainer').selectOption(trainer);await p.locator('#month').fill(payMonth);
 await p.locator('#filters button').click();
 await p.locator('button[data-session="'+id+'"]').click();await p.locator('#selected').waitFor();
}
await selectPay(supportId);
if(!(await p.locator('#selected').textContent()).includes('미입력'))throw Error();
await p.locator('#amount').fill('9'.repeat(8192));
const oversized=p.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith(payBase+'/'+supportId));
await p.locator('#save').click();const tooBig=await oversized;
await p.getByText('요청 크기를 초과했습니다. 입력을 줄여 다시 저장하세요.',{exact:true}).waitFor();
checks.support_pay_oversize_is_definitive=tooBig.status()===413&&await p.locator('#open').isHidden()&&
 await p.locator('#amount').isEditable()&&await p.locator('#selected').isVisible();
const missingRoute='**/api/v1'+payBase+'/'+supportId;
let missingPay;
await p.locator('#amount').fill('50000');
await p.route(missingRoute,async route=>{missingPay=route.request().postDataJSON();
 await route.abort('failed');},{times:1});
await p.locator('#save').click();
await p.waitForFunction(()=>document.querySelector('#message').textContent.includes('결과를 확인할 수 없습니다'));
const missingButton=p.locator('button[data-operation="'+missingPay.operation_id+'"]');
await missingButton.click();await p.locator('#retry').waitFor();
await p.locator('#retry-amount').fill('60000');await p.locator('#retry button').click();
await p.getByText('처음 제출한 금액과 사유를 입력해 주세요.',{exact:true}).waitFor();
await selectPay(supportId);
await p.locator('#amount').fill('0');
if(!await p.locator('#save').isDisabled())throw Error();
await p.locator('#reason').fill('가상 지원 보상 제외');
const payTarget='**/api/v1'+payBase+'/'+supportId;
let zeroAck=false,firstAmountOperation,payWrites=0;
const countPay=req=>{if(req.method()==='POST'&&req.url().endsWith(payBase+'/'+supportId)&&
 req.postDataJSON().operation_id!==missingPay.operation_id)payWrites++;};
p.on('request',countPay);
await p.route(payTarget,async route=>{
 firstAmountOperation=route.request().postDataJSON().operation_id;
 const r=await route.fetch(),data=await r.json();zeroAck=r.status()===200&&data.amount_won==='0';
 await route.abort('failed');},{times:1});
await p.locator('#save').click();
await p.waitForFunction(()=>document.querySelector('#message').textContent.includes('결과를 확인할 수 없습니다'));
await p.reload();await p.locator('button[data-operation="'+firstAmountOperation+'"]').click();
await p.getByText('이전 요청으로 저장되었습니다.',{exact:true}).waitFor();
await selectPay(supportId);
checks.support_pay_zero_and_lost_ack=zeroAck&&payWrites===1&&await p.locator('#amount').inputValue()==='0'&&
 (await p.locator('#selected').innerText()).includes('0원');
await missingButton.click();
await p.getByText('수업 상태가 변경되어 이전 요청은 반영될 수 없습니다.',{exact:true}).waitFor();
checks.support_pay_obsolete_request_cannot_overwrite=await missingButton.count()===0&&
 (await api(payBase+'/'+supportId,missingPay)).status===409;
await selectPay(supportId);
const exactWon='9007199254740993123456789012345678901234567890';
await p.locator('#amount').fill(exactWon);
if(!await p.locator('#save').isDisabled())throw Error();
await p.locator('#reason').fill('가상 조정');await p.locator('#save').click();
await p.getByText('지원 수업 보상 금액을 저장했습니다.',{exact:true}).waitFor();
await selectPay(supportId);
checks.support_pay_exact_correction_history=await p.locator('#amount').inputValue()===exactWon&&
 (await p.locator('#changes').innerText()).includes('0 → '+exactWon+'원')&&payWrites===2&&
 await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth);
p.off('request',countPay);

stage='admin-training-cancel';
await p.goto(cfg.origin+'/account');
await p.locator('#training-cancellations-link').click();
await p.locator('#branch option[value="'+b+'"]').waitFor({state:'attached'});
await p.locator('#branch').selectOption(b);await p.locator('#day').fill(dayValue);
await p.locator('#find button').click();
const selectSession=p.locator('button[data-session="'+firstTraining.operation_id+'"]');
await selectSession.waitFor();
const visibleCode='수업 코드 '+firstTraining.operation_id;
const rowMatches=(await selectSession.locator('..').innerText()).includes(visibleCode);
await selectSession.click();
checks.cancellation_admin_finds_actual_performed_class=rowMatches&&
 (await p.locator('#description').innerText()).includes(visibleCode)&&await selectSession.isVisible()&&
 (await p.locator('#sessions').innerText()).includes(rememberedCode)&&
 !(await p.locator('main').innerText()).includes('010200000')&&
 !(await p.locator('main').innerText()).includes('지급액')&&
 await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth);
await p.locator('#back').click();
await p.locator('#selected').waitFor({state:'hidden'});
await selectSession.click();await p.locator('#reason').fill('가상 중복 수업 취소');
const cancelPath='/api/v1/admin/training-cancellations/sessions/'+firstTraining.operation_id;
let cancelled=false,cancelWrites=0;
p.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith(cancelPath))cancelWrites++;});
await p.route('**'+cancelPath,async route=>{
 const res=await route.fetch(),ack=await res.json();
 cancelled=res.status()===200&&ack.session_id===firstTraining.operation_id&&
 Object.keys(ack).sort().join(',')==='cancelled_at,operation_id,performed_branch,session_id';
 await route.abort('failed');},{times:1});
await p.locator('#submit').click();
await p.waitForFunction(()=>document.querySelector('#message').textContent.includes('취소 결과를 확인할 수 없습니다'));
await p.reload();await p.locator('#check').click();
await p.waitForFunction(()=>document.querySelector('#message').textContent.includes('이전 요청으로 수업이 취소'));
await p.locator('#branch').selectOption(b);await p.locator('#day').fill(dayValue);
await p.locator('#find button').click();await p.getByText(/취소됨/).waitFor();
checks.cancellation_lost_ack_reload_single_write=cancelled&&cancelWrites===1&&
 await selectSession.count()===0&&await p.locator('#check').isHidden();

stage='admin-uncertain-history';
const lateId=(await past.json()).receipt.id,anotherId=(await separateResponse.json()).receipt.id;
async function openClass(id){
 await p.locator('#branch').selectOption(a);await p.locator('#day').fill(dayValue);
 await p.locator('#find button').click();
 await p.locator('button[data-session="'+id+'"]').click();
}
await openClass(lateId);await p.locator('#reason').fill('가상 지연 취소');
const lateRoute='/admin/training-cancellations/sessions/'+lateId;
let lateCancel;
await p.route('**/api/v1'+lateRoute,async route=>{
 lateCancel=route.request().postDataJSON();await route.abort('failed');},{times:1});
await p.locator('#submit').click();
await p.waitForFunction(()=>document.querySelector('#message').textContent.includes('취소 결과를 확인할 수 없습니다'));
await p.locator('#check').click();await p.locator('#resume').click();
const archived=p.locator('#operations button[data-operation="'+lateCancel.operation_id+'"]');
await archived.waitFor();
await openClass(anotherId);await p.locator('#reason').fill('가상 별개 취소');
await p.locator('#submit').click();
await p.getByText('수업을 취소했습니다.',{exact:true}).waitFor();
if(!await archived.isVisible()||(await api(lateRoute,lateCancel)).status!==200)throw Error();
if((await api('/auth/logout',{})).status!==204)throw Error();
await signin(p,'support.branch',cfg.branchPassword);await p.goto(cfg.origin+'/training-cancellations');
await p.locator('#find button').waitFor();
await p.waitForFunction(()=>!document.querySelector('#find button').disabled);
const actorIsolated=await p.locator('#operations button').count()===0&&
 (await api('/admin/training-cancellations/operations/'+lateCancel.operation_id)).status===404;
if((await api('/auth/logout',{})).status!==204)throw Error();
await signin();await p.goto(cfg.origin+'/training-cancellations');await archived.click();
await p.waitForFunction(()=>document.querySelector('#message').textContent.includes('이전 요청으로 수업이 취소'));
checks.cancellation_uncertain_keeps_receipt_across_new_work_and_actor=actorIsolated&&
 await archived.count()===0&&await p.locator('#check').isHidden();

stage='cancelled-support-pay-history';
await p.goto(cfg.origin+'/support-pay');await selectPay(supportId);
checks.support_pay_cancelled_keeps_history_only=await p.locator('#pay').isHidden()&&
 (await p.locator('#selected').innerText()).includes('취소됨')&&
 (await p.locator('#changes').innerText()).includes(exactWon);
await trainerContext.close();
for(const key of required)if(checks[key]!==true)throw Error();
fs.writeFileSync(path.join(R,'browser-results.json'),JSON.stringify({checks,browser:browser.version()}));
}catch{console.error('WORKFORCE_BROWSER_FAILED stage='+stage);console.error('WORKFORCE_DIAGNOSTIC='+JSON.stringify(checks));process.exitCode=1;}
finally{for(const release of releases)release();if(browser)await browser.close();}})();
