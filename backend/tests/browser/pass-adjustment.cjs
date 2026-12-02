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
async function ready(){await p.waitForFunction(()=>!document.querySelector('#save').matches(':disabled'));}
async function current(id,version){await p.waitForFunction(v=>document.querySelector('#selection').textContent.includes('v'+v),version);await ready();return (await api('/admin/members/'+id)).body;}
async function createBranch(code){const r=await api('/admin/branches',{code,name:'가상 '+code});if(r.status!==201)throw Error();return r.body.id;}
async function fill(name,phone='010-2000-0000'){await p.locator('#name').fill(name);await p.locator('#phone').fill(phone);}
stage='login';await signin();checks.trusted_https=await p.evaluate(()=>isSecureContext);
checks.management_menu=await p.locator('#pass-management-link').getAttribute('href')==='/pass-management';
const a=await createBranch('ADJUST-A'),b=await createBranch('ADJUST-B');
const tr=await api('/admin/trainers',{operation_id:await uuid(),name:'가상 Trainer',phone:'가상',home_branch_id:a,
rate_percent:0,fixed_amount_won:'0',base_salary_won:'0',base_salary_start_month:'2020-01'});if(tr.status!==201)throw Error();
const member=await api('/admin/members',{operation_id:await uuid(),name:'가상 회원',phone:'01020000000',home_branch_id:a});if(member.status!==200)throw Error();
const product=await api('/admin/products',{operation_id:await uuid(),name:'X'.repeat(200),price_won:'0',session_count:'5',payment_type:'RATE',is_service:false});if(product.status!==200)throw Error();
async function issue(branch){const r=await api('/admin/passes',{operation_id:await uuid(),issued_branch_id:branch,expected_branch_version:1,
member_id:member.body.current_member.id,expected_member_version:1,trainer_id:tr.body.trainer.id,expected_trainer_version:1,
product_id:product.body.current_product.id,expected_product_version:1});if(r.status!==200)throw Error();return r.body;}
const issuedA=await issue(a),issuedB=await issue(b),id=issuedB.pass_record.id;
const statePath='/admin/pass-management/passes/'+id;
await p.locator('#pass-management-link').click();await p.locator('#members button').filter({hasText:id}).click();
await p.waitForFunction(()=>document.querySelector('#selection').textContent.includes('v1'));
stage='expiration-ack-loss';const expiry='**/api/v1'+statePath+'/expiration';let expiredCommand;
await p.route(expiry,async route=>{expiredCommand=route.request().postDataJSON();const r=await route.fetch();if(r.status()!==200)throw Error();await route.abort('failed');});
await p.locator('#reason').fill('조정 전 수동 만료');await p.locator('#expire').click();
await p.waitForFunction(()=>document.querySelector('#message').textContent.includes('불명확'));await p.unroute(expiry);
const hugeDelta='9223372036854775808',huge='9223372036854775813';
const increased=await api(statePath+'/adjustments',{operation_id:await uuid(),expected_balance_version:1,expected_state_version:2,delta:hugeDelta,reason:'가상 큰 값 추가'});if(increased.status!==200)throw Error();
await p.locator('#reconcile').click();await p.waitForFunction(()=>document.querySelector('#selection').textContent.includes('v2'));
checks.expiration_recovery_committed_and_current_balance_distinct=await p.locator('#message').textContent().then(t=>t.includes('당시 잔여 5회')&&t.includes('현재 잔여 '+huge+'회'));
checks.issue_original_unchanged=JSON.stringify((await api('/admin/pass-operations/'+issuedB.operation_id)).body)===JSON.stringify(issuedB);
checks.expiration_receipt_original_balance=(await api('/admin/pass-state-operations/'+expiredCommand.operation_id)).body.committed_state.remaining_sessions==='5';
stage='decrease-zero';await p.setViewportSize({width:390,height:844});
checks.signed_keyboard_available=await p.locator('#delta').getAttribute('inputmode')==='text';
await p.locator('#delta').fill('-'+huge);await p.locator('#reason').fill('잔여를 0으로');
checks.exact_bigint_preview=(await p.locator('#adjust-preview').textContent()).includes('조정 후 잔여 0회');
await p.locator('#adjust').click();await p.waitForFunction(()=>document.querySelector('#message').textContent.includes('현재 잔여 0회'));
let state=(await api(statePath)).body;
checks.zero_preserves_manual_expiration=state.remaining_sessions==='0'&&state.manual_expired===true&&state.balance_version===3;
checks.mobile_390_long_name_quantity=await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth);
await p.locator('#reason').fill('명시적 만료 해제');await p.locator('#release').click();
await p.waitForFunction(()=>document.querySelector('#selection').textContent.includes('v3'));
await p.locator('#delta').fill('+2');await p.locator('#reason').fill('소진 후 다시 추가');await p.locator('#adjust').click();
await p.waitForFunction(()=>document.querySelector('#message').textContent.includes('현재 잔여 2회'));
state=(await api(statePath)).body;
checks.exhausted_addition_without_new_status=state.remaining_sessions==='2'&&state.manual_expired===false&&state.balance_version===4;
stage='zero-noop';let zero;const write='**/api/v1'+statePath+'/adjustments';
await p.route(write,async route=>{zero=route.request().postDataJSON();await route.continue();});
await p.locator('#delta').fill('0');await p.locator('#reason').fill('0 증감 확인');await p.locator('#adjust').click();
await p.waitForFunction(()=>document.querySelector('#message').textContent.includes('변경이 없습니다'));await p.unroute(write);
checks.zero_noop_balance_version_unchanged=zero.delta==='0'&&(await api(statePath)).body.balance_version===4;
const negative=await api(statePath+'/adjustments',{operation_id:await uuid(),expected_balance_version:4,expected_state_version:3,delta:'-3',reason:'가상 음수 거부'});
checks.negative_balance_rejected_whole=negative.status===409&&(await api(statePath)).body.remaining_sessions==='2';
stage='missing-stale';let unsubmitted;
await p.route(write,async route=>{unsubmitted=route.request().postDataJSON();await route.abort('failed');});
await p.locator('#delta').fill('1');await p.locator('#reason').fill('미전달 조정');await p.locator('#adjust').click();
await p.waitForFunction(()=>document.querySelector('#message').textContent.includes('불명확'));await p.unroute(write);
const advance=await api(statePath+'/adjustments',{operation_id:await uuid(),expected_balance_version:4,expected_state_version:3,delta:'1',reason:'다른 가상 조정'});if(advance.status!==200)throw Error();
let retry;await p.route(write,async route=>{retry=route.request().postDataJSON();await route.continue();});
await p.locator('#reconcile').click();await p.waitForFunction(()=>document.querySelector('#message').textContent.includes('다시 조회')||document.querySelector('#message').textContent.includes('새 사유'));await p.unroute(write);
checks.adjustment404_retry409_fresh=JSON.stringify(retry)===JSON.stringify(unsubmitted)&&await p.locator('#reason').inputValue()===''&&await p.locator('#operation').textContent()==='';
let fresh;await p.route(write,async route=>{fresh=route.request().postDataJSON();await route.continue();});
await p.locator('#delta').fill('1');await p.locator('#reason').fill('새 버전 조정');await p.locator('#adjust').click();
await p.waitForFunction(()=>document.querySelector('#message').textContent.includes('현재 잔여 4회'));await p.unroute(write);
checks.fresh_uuid_and_balance_cas=fresh.operation_id!==unsubmitted.operation_id&&fresh.expected_balance_version===5;
stage='same-actor-new-session';await p.route(write,route=>route.abort('failed'));
await p.locator('#delta').fill('1');await p.locator('#reason').fill('옛 세션 사유');await p.locator('#adjust').click();
await p.waitForFunction(()=>document.querySelector('#message').textContent.includes('불명확'));await p.unroute(write);
const replacement=await context.newPage();await replacement.goto(cfg.origin+'/account');await api('/auth/logout',{},replacement);await signin(replacement);
let oldPosts=0;const postObserver=r=>{if(r.method()==='POST'&&r.url().endsWith(statePath+'/adjustments'))oldPosts++;};p.on('request',postObserver);
await p.locator('#reconcile').click();await p.waitForFunction(()=>document.querySelector('#message').textContent.includes('관리 범위가 변경'));
checks.new_session_old_adjustment_post_zero=oldPosts===0&&await p.locator('#delta').inputValue()===''&&await p.locator('#reason').inputValue()==='';p.off('request',postObserver);
stage='ba-a-operator-b';const issued=await api('/admin/accounts',{login_id:'adjust.branch',branch_id:a},replacement);if(issued.status!==201)throw Error();
const baContext=await browser.newContext({ignoreHTTPSErrors:false}),ba=await baContext.newPage();
await ba.goto(issued.body.setup_link);await ba.locator('#password').fill(cfg.branchPassword);
const complete=ba.waitForResponse(r=>r.url().endsWith('/auth/credentials/complete'));await ba.locator('#submit').click();if((await complete).status()!==204)throw Error();
const lookup=await api('/admin/operator-roles/lookup',{login_id:'adjust.branch',branch_id:b},replacement);
const granted=await api('/admin/operator-roles/'+lookup.body.account_id+'/changes',{operation_id:await uuid(),expected_account_version:lookup.body.account_version,
expected_operator_version:0,branch_id:b,desired_granted:true},replacement);if(granted.status!==200)throw Error();
await signin(ba,'adjust.branch',cfg.branchPassword);await ba.locator('#pass-management-link').click();
await ba.locator('#members button').filter({hasText:issuedA.pass_record.id}).click();
await ba.waitForFunction(()=>document.querySelector('#selection').textContent.includes('v1'));
checks.ba_a_operator_b_adjustment_scope=await ba.locator('#members button').count()===1&&
(await api(statePath+'/adjustments',{operation_id:await uuid(),expected_balance_version:6,expected_state_version:3,delta:'1',reason:'허용 밖'},ba)).status===404;
await ba.locator('#delta').fill('-5');await ba.locator('#reason').fill('현재 발급 지점 조정');await ba.locator('#adjust').click();
await ba.waitForFunction(()=>document.querySelector('#message').textContent.includes('현재 잔여 0회'));
checks.ba_actual_zero_adjustment=(await api('/admin/pass-management/passes/'+issuedA.pass_record.id,undefined,ba)).body.remaining_sessions==='0';
await baContext.close();
for(const key of required)if(checks[key]!==true)throw Error();
fs.writeFileSync(path.join(R,'browser-results.json'),JSON.stringify({checks,browser:browser.version()}));
}catch{console.error('WORKFORCE_BROWSER_FAILED stage='+stage);console.error('WORKFORCE_DIAGNOSTIC='+JSON.stringify(checks));process.exitCode=1;}
finally{for(const release of releases)release();if(browser)await browser.close();}})();
