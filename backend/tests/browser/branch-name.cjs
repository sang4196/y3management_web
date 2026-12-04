 'use strict';
const fs=require('fs'),path=require('path'),root=process.env.Y3_BROWSER_RUN;
const required=JSON.parse(fs.readFileSync(path.join(root,'required-checks.json')));
const cfg=JSON.parse(fs.readFileSync(path.join(root,'input.json'))),checks={};
let stage='browser-start',browser,releaseHeld;
(async()=>{try{
 const {chromium}=require(path.join(root,'playwright-core'));
 browser=await chromium.launch({executablePath:path.join(root,'browser-binaries/chrome'),
 headless:true,chromiumSandbox:true,args:['--no-proxy-server','--disable-background-networking']});
 const masterContext=await browser.newContext({ignoreHTTPSErrors:false});
 const master=await masterContext.newPage();
 async function signIn(page,identifier,password,label){
  stage=label+'-login';
  await page.goto(cfg.origin+'/login');
  await page.locator('#identifier').fill(identifier);await page.locator('#password').fill(password);
  const result=page.waitForResponse(response=>response.url().endsWith('/auth/login'));
  await page.locator('#password-form button').click();if((await result).status()!==204)throw Error();
  stage=label+'-account';
  const account=await page.goto(cfg.origin+'/account');
  if(account?.status()!==200||!page.url().endsWith('/account'))throw Error();
  await page.locator('#branches-link').waitFor();
 }
 async function api(page,endpoint,body){return page.evaluate(async({endpoint,body})=>{
 const actor=await(await fetch('/api/v1/auth/me')).json();
 const headers={'X-Y3-Expected-Actor':actor.account_id};
 if(body){const token=await(await fetch('/api/v1/auth/csrf',{headers:{'X-Y3-Client':'browser'}})).json();
 headers['X-CSRF-Token']=token.csrf_token;headers['Content-Type']='application/json';}
 const response=await fetch('/api/v1'+endpoint,{method:body?'POST':'GET',headers,
 ...(body?{body:JSON.stringify(body)}:{})});
 return {status:response.status,body:await response.json()};},{endpoint,body});}
 const editPath=id=>'/admin/branches/'+id+'/name';
 const profilePath=id=>'/admin/branches/'+id+'/profile';
 const isProfileRead=(request,id)=>request.method()==='GET'&&request.url().endsWith(profilePath(id));
 function awaitRoute(promised){
  let timeout;
  return Promise.race([promised,new Promise((_,reject)=>timeout=setTimeout(()=>reject(Error()),15000))])
   .finally(()=>clearTimeout(timeout));
 }
 const row=(page,id)=>page.locator('#branch-list button[data-branch="'+id+'"]');
 async function select(page,branch,name){
  await row(page,branch).click();
  await page.waitForFunction(expected=>document.querySelector('#branch-name').value===expected&&
   !document.querySelector('#branch-name-save').matches(':disabled'),name);
 }
 async function waitMessage(page,expected){
  await page.waitForFunction(value=>document.querySelector('#branch-message').textContent.includes(value),
  expected);
 }
 const create=(page,code,name)=>api(page,'/admin/branches',{code,name});
 await signIn(master,'master.test',cfg.masterPassword,'master');
 stage='master-list';
 const first=await create(master,'NAME-A','가상 첫 지점');
 const second=await create(master,'NAME-B','가상 둘째 지점');
 if(first.status!==201||second.status!==201)throw Error();
 const a=first.body.id,b=second.body.id,longName='X'.repeat(128);
 await master.locator('#branches-link').click();
 await row(master,a).waitFor();await row(master,b).waitFor();
 checks.trusted_admin_entry=await master.evaluate(()=>isSecureContext)&&
 master.url().endsWith('/branches')&&await master.locator('#branch-list button').count()===2;

 stage='late-detail-route-a';
 const heldPath='**/api/v1'+profilePath(a);
 let receive;
 const routed=new Promise(resolve=>receive=resolve),gate=new Promise(resolve=>releaseHeld=resolve);
 await master.route(heldPath,async route=>{
  if(!isProfileRead(route.request(),a)){await route.fallback();return;}
  receive(route);await gate;
 },{times:1});
 const oldBrowserRequest=master.waitForRequest(request=>isProfileRead(request,a));
 await row(master,a).click();
 stage='late-detail-browser-get-a';
 const requestA=await oldBrowserRequest;
 stage='late-detail-bound-route-a';
 const held=await awaitRoute(routed);
 if(held.request()!==requestA)throw Error();
 stage='late-detail-upstream-a';
 const old=await held.fetch();
 stage='late-detail-upstream-a-'+old.status();
 if(old.status()!==200||(await old.json()).id!==a)throw Error();
 stage='late-detail-current-b';
 const readB=master.waitForResponse(response=>isProfileRead(response.request(),b));
 await select(master,b,'가상 둘째 지점');
 const currentB=await readB;
 if(currentB.status()!==200||(await currentB.json()).id!==b)throw Error();
 stage='late-detail-deliver-a';
 const delivered=requestA.response();
 await held.fulfill({response:old});releaseHeld();
 const late=await awaitRoute(delivered);
 if(late?.request()!==requestA||(await late.json()).id!==a)throw Error();
 stage='late-detail-settled';
 await master.waitForLoadState('networkidle');
 checks.late_detail_preserves_current_selection=late?.status()===200&&
 await master.locator('#branch-name').inputValue()==='가상 둘째 지점'&&
 await master.locator('#branch-code').textContent()==='코드 NAME-B'&&
 await master.locator('#branch-name-save').isEnabled();

 stage='late-detail-error';
 let receiveError,releaseError;
 const errorRoute=new Promise(resolve=>receiveError=resolve);
 const errorGate=new Promise(resolve=>releaseError=resolve);
 releaseHeld=releaseError;
 await master.route(heldPath,async route=>{
  if(!isProfileRead(route.request(),a)){await route.fallback();return;}
  receiveError(route);await errorGate;
 },{times:1});
 const pendingError=master.waitForRequest(request=>isProfileRead(request,a));
 await row(master,a).click();
 stage='late-detail-error-browser-get-a';
 const requestError=await pendingError;
 stage='late-detail-error-route-a';
 const failed=await awaitRoute(errorRoute);
 if(failed.request()!==requestError)throw Error();
 stage='late-detail-error-current-b';
 await select(master,b,'가상 둘째 지점');
 stage='late-detail-error-abort-a';
 const observedFailure=master.waitForEvent('requestfailed',request=>request===requestError);
 await failed.abort('failed');releaseError();
 const failedRequest=await observedFailure;await master.waitForLoadState('networkidle');
 checks.late_detail_error_preserves_current_selection=!!failedRequest.failure()&&
 await master.locator('#branch-name').inputValue()==='가상 둘째 지점'&&
 await master.locator('#branch-message').textContent()===''&&
 await master.locator('#branch-name-save').isEnabled();

 stage='master-save';
 await master.setViewportSize({width:390,height:844});
 await master.locator('#branch-name').fill(longName);
 const stored=master.waitForResponse(response=>response.request().method()==='POST'&&
 response.url().endsWith(editPath(b)));
 await master.locator('#branch-name-save').click();
 const saved=await stored;
 await waitMessage(master,'지점명을 변경했습니다.');
 checks.master_save_refreshes_current_values=saved.status()===200&&
 saved.request().postDataJSON().expected_version==='1'&&
 (await saved.json()).version==='2'&&await row(master,b).textContent()==='NAME-B · '+longName;
 checks.mobile_long_name=await master.evaluate(()=>document.documentElement.scrollWidth<=innerWidth);

 stage='stale-cas';
 const concurrent=await api(master,editPath(b),{expected_version:'2',name:'가상 현재 이름'});
 if(concurrent.status!==200)throw Error();
 let writes=0;
 const count=request=>{if(request.method()==='POST'&&request.url().endsWith(editPath(b)))writes++;};
 master.on('request',count);
 await master.locator('#branch-name').fill('가상 충돌 이름');
 const rejected=master.waitForResponse(response=>response.request().method()==='POST'&&
 response.url().endsWith(editPath(b)));
 await master.locator('#branch-name-save').click();
 const stale=await rejected;
 await waitMessage(master,'다른 변경 사항을 불러왔습니다.');
 checks.cas_conflict_loads_current_without_retry=stale.status()===409&&writes===1&&
 stale.request().postDataJSON().expected_version==='2'&&
 await master.locator('#branch-name').inputValue()==='가상 현재 이름'&&
 await row(master,b).textContent()==='NAME-B · 가상 현재 이름';

 stage='unknown-ack-ready';
 await master.waitForFunction(()=>document.querySelector('#branch-name').value==='가상 현재 이름'&&
  !document.querySelector('#branch-name-save').matches(':disabled'));
 const beforeAck=await api(master,editPath(b));
 if(beforeAck.status!==200||beforeAck.body.version!=='3'||beforeAck.body.name!=='가상 현재 이름')throw Error();
 const lostName='가상 응답 유실 이름';
 await master.locator('#branch-name').fill(lostName);
 const ackPath='**/api/v1'+editPath(b);
 const isAckPost=request=>request.method()==='POST'&&request.url().endsWith(editPath(b));
 let receiveAck,releaseAck,ackIntercepted=false;
 const ackRoute=new Promise(resolve=>receiveAck=resolve),ackGate=new Promise(resolve=>releaseAck=resolve);
 releaseHeld=releaseAck;
 const holdAck=async route=>{
  if(!isAckPost(route.request())||ackIntercepted){await route.fallback();return;}
  ackIntercepted=true;receiveAck(route);await ackGate;
 };
 await master.route(ackPath,holdAck);
 stage='unknown-ack-browser-post';
 const posted=master.waitForRequest(isAckPost);
 await master.locator('#branch-name-save').click();
 const browserPost=await posted,route=await ackRoute;
 if(route.request()!==browserPost||browserPost.postDataJSON().expected_version!=='3'||
   browserPost.postDataJSON().name!==lostName)throw Error();
 stage='unknown-ack-server-post';
 const response=await route.fetch();
 stage='unknown-ack-server-'+response.status();
 if(response.status()!==200)throw Error();
 const committed=await response.json();
 if(!committed.changed||committed.version!=='4'||committed.name!==lostName)throw Error();
 stage='unknown-ack-browser-failure';
 const ackFailed=master.waitForEvent('requestfailed',request=>request===browserPost);
 await route.abort('failed');releaseAck();
 const browserFailure=await ackFailed;
 if(!browserFailure.failure())throw Error();
 await master.unroute(ackPath,holdAck);
 stage='unknown-ack-ui-refresh';
 await waitMessage(master,'저장 결과를 확인할 수 없습니다.');
 stage='unknown-ack-readback';
 const current=await api(master,editPath(b));
 checks.unknown_ack_checks_current_without_retry=committed.changed===true&&
 !!browserFailure.failure()&&writes===2&&current.status===200&&
 current.body.version==='4'&&current.body.name===lostName&&
 await master.locator('#branch-name').inputValue()===current.body.name&&
 !(await master.locator('#branch-message').textContent()).includes('변경했습니다');
 master.off('request',count);

 stage='branch-admin';
 const invitation=await api(master,'/admin/accounts',{login_id:'branch.name.admin',branch_id:a});
 if(invitation.status!==201)throw Error();
 const adminContext=await browser.newContext({ignoreHTTPSErrors:false}),admin=await adminContext.newPage();
 await admin.goto(invitation.body.setup_link);await admin.locator('#password').fill(cfg.branchPassword);
 const activated=admin.waitForResponse(response=>response.url().endsWith('/auth/credentials/complete'));
 await admin.locator('#submit').click();if((await activated).status()!==204)throw Error();
 await signIn(admin,'branch.name.admin',cfg.branchPassword,'branch-admin');
 stage='branch-admin-list';
 await admin.locator('#branches-link').click();await select(admin,a,'가상 첫 지점');
 const ownOnly=await admin.locator('#branch-list button').count()===1&&(await api(admin,editPath(b))).status===404;
 await admin.locator('#branch-name').fill('가상 내 지점');
 const ownWrite=admin.waitForResponse(response=>response.request().method()==='POST'&&
 response.url().endsWith(editPath(a)));
 await admin.locator('#branch-name-save').click();const own=await ownWrite;
 await waitMessage(admin,'지점명을 변경했습니다.');
 checks.branch_admin_own_scope_and_save=ownOnly&&own.status()===200&&
 own.request().postDataJSON().expected_version==='1'&&await row(admin,a).textContent()==='NAME-A · 가상 내 지점';
 const legacy=await api(master,'/branches/'+a);
 checks.legacy_branch_details_unchanged=legacy.status===200&&
 Object.keys(legacy.body).sort().join(',')==='code,id,name'&&
 legacy.body.code==='NAME-A'&&legacy.body.id===a&&legacy.body.name==='가상 내 지점';
 await adminContext.close();await masterContext.close();
 for(const name of required)if(checks[name]!==true)throw Error();
 fs.writeFileSync(path.join(root,'browser-results.json'),JSON.stringify({checks,browser:browser.version()}));
}catch{console.error('WORKFORCE_BROWSER_FAILED stage='+stage);
 console.error('WORKFORCE_DIAGNOSTIC='+JSON.stringify(checks));process.exitCode=1;
}finally{if(releaseHeld)releaseHeld();if(browser)await browser.close();}})();
