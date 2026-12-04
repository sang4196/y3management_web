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
  const login=page.waitForResponse(response=>response.url().endsWith('/auth/login'));
  await page.locator('#password-form button').click();if((await login).status()!==204)throw Error();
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
 const branchPath=(id,field)=>'/admin/branches/'+id+'/'+field;
 const isContact=(request,id)=>request.method()==='POST'&&request.url().endsWith(branchPath(id,'contact'));
 const row=(page,id)=>page.locator('#branch-list button[data-branch="'+id+'"]');
 const message=page=>page.locator('#branch-message');
 const number=page=>page.locator('#branch-contact');
 async function select(page,id,expected){
  await row(page,id).click();
  await page.waitForFunction(value=>document.querySelector('#branch-contact').value===value&&
   !document.querySelector('#branch-contact-save').matches(':disabled'),expected);
 }
 async function waitMessage(page,expected){
  await page.waitForFunction(value=>document.querySelector('#branch-message').textContent.includes(value),
   expected);
 }
 async function save(page,id,draft){
  await number(page).fill(draft);
  const result=page.waitForResponse(response=>isContact(response.request(),id));
  await page.locator('#branch-contact-save').click();
  return result;
 }

 await signIn(master,'master.test',cfg.masterPassword,'master');
 stage='new-branch';
 const a=await api(master,'/admin/branches',{code:'CONTACT-A',name:'가상 연락처 지점'});
 const b=await api(master,'/admin/branches',{code:'CONTACT-B',name:'가상 범위 밖 지점'});
 if(a.status!==201||b.status!==201)throw Error();const branch=a.body.id,other=b.body.id;
 await master.locator('#branches-link').click();await select(master,branch,'');
 const profile=await api(master,branchPath(branch,'profile'));
 checks.trusted_new_branch_contact_optional=await master.evaluate(()=>isSecureContext)&&
  profile.status===200&&profile.body.representative_contact===null&&profile.body.version==='1'&&
  await number(master).inputValue()===''&&Object.keys(a.body).sort().join(',')==='code,id,name';

 stage='invalid-contact';
 const rejected=await save(master,branch,'070-0000-0000');
 await waitMessage(master,'국내 일반전화');
 const untouched=await api(master,branchPath(branch,'profile'));
 checks.invalid_format_keeps_current=rejected.status()===422&&
  JSON.stringify(await rejected.json())===JSON.stringify({detail:'invalid_request'})&&
  untouched.body.version==='1'&&untouched.body.representative_contact===null;

 stage='save-contact';
 const saved=await save(master,branch,'01000000000');await waitMessage(master,'대표 연락처를 변경했습니다.');
 const committed=await saved.json();
 checks.contact_saved_canonical=saved.status()===200&&saved.request().postDataJSON().expected_version==='1'&&
  committed.version==='2'&&committed.representative_contact==='010-0000-0000'&&
  await number(master).inputValue()==='010-0000-0000';
 const legacy=await api(master,'/branches/'+branch);
 const name=await api(master,branchPath(branch,'name'));
 checks.name_and_public_contracts_unchanged=legacy.status===200&&name.status===200&&
  Object.keys(legacy.body).sort().join(',')==='code,id,name'&&
  Object.keys(name.body).sort().join(',')==='code,id,name,version'&&
  legacy.body.name===a.body.name&&name.body.version==='2';

 stage='shared-cas';
 const renamed=await api(master,branchPath(branch,'name'),{expected_version:'2',name:'가상 새 지점명'});
 if(renamed.status!==200)throw Error();
 const stale=await save(master,branch,'140000');await waitMessage(master,'다른 변경 사항을 불러왔습니다.');
 checks.name_revision_conflicts_contact_and_reloads=stale.status()===409&&
  stale.request().postDataJSON().expected_version==='2'&&
  await number(master).inputValue()==='010-0000-0000'&&
  await master.locator('#branch-name').inputValue()==='가상 새 지점명';

 stage='explicit-clear';
 const cleared=await save(master,branch,'');await waitMessage(master,'대표 연락처를 비웠습니다.');
 const empty=await cleared.json();
 checks.explicit_clear_with_null=cleared.status()===200&&
  cleared.request().postDataJSON().representative_contact===null&&
  cleared.request().postDataJSON().expected_version==='3'&&empty.version==='4'&&
  empty.representative_contact===null&&await number(master).inputValue()==='';

 stage='ack-ready';
 await master.waitForFunction(()=>!document.querySelector('#branch-contact-save').matches(':disabled')&&
  document.querySelector('#branch-contact').value==='');
 await number(master).fill('140000');
 let sent=0;
 const record=request=>{if(isContact(request,branch))sent++;};
 master.on('request',record);
 const match='**/api/v1'+branchPath(branch,'contact');
 let receive,release,intercepted=false;
 const routeReady=new Promise(resolve=>receive=resolve),gate=new Promise(resolve=>release=resolve);
 releaseHeld=release;
 const hold=async route=>{
  if(!isContact(route.request(),branch)||intercepted){await route.fallback();return;}
  intercepted=true;receive(route);await gate;
 };
 await master.route(match,hold);
 stage='ack-browser-post';
 const outbound=master.waitForRequest(request=>isContact(request,branch));
 await master.locator('#branch-contact-save').click();
 const request=await outbound,entry=await routeReady;
 if(entry.request()!==request||request.postDataJSON().expected_version!=='4')throw Error();
 stage='ack-server-post';
 const upstream=await entry.fetch();
 stage='ack-server-'+upstream.status();
 if(upstream.status()!==200)throw Error();
 const upstreamBody=await upstream.json();
 if(upstreamBody.version!=='5'||upstreamBody.representative_contact!=='1400-00')throw Error();
 stage='ack-browser-failure';
 const failed=master.waitForEvent('requestfailed',event=>event===request);
 await entry.abort('failed');release();
 const observed=await failed;await master.unroute(match,hold);
 stage='ack-current-profile';
 await waitMessage(master,'저장 결과를 확인할 수 없습니다.');
 const actual=await api(master,branchPath(branch,'profile'));
 checks.unknown_ack_checks_current_without_retry=!!observed.failure()&&sent===1&&actual.status===200&&
  actual.body.version==='5'&&actual.body.representative_contact==='1400-00'&&
  await number(master).inputValue()==='1400-00'&&!(await message(master).textContent()).includes('변경했습니다');
 master.off('request',record);

 stage='branch-admin-setup';
 const invitation=await api(master,'/admin/accounts',{login_id:'contact.branch.admin',branch_id:branch});
 if(invitation.status!==201)throw Error();
 const adminContext=await browser.newContext({ignoreHTTPSErrors:false}),admin=await adminContext.newPage();
 await admin.goto(invitation.body.setup_link);await admin.locator('#password').fill(cfg.branchPassword);
 const activation=admin.waitForResponse(response=>response.url().endsWith('/auth/credentials/complete'));
 await admin.locator('#submit').click();if((await activation).status()!==204)throw Error();
 await signIn(admin,'contact.branch.admin',cfg.branchPassword,'branch-admin');
 stage='branch-admin-contact';
 await admin.locator('#branches-link').click();await select(admin,branch,'1400-00');
 const scoped=await api(admin,branchPath(other,'profile'));
 const own=await save(admin,branch,'1600-0000');await waitMessage(admin,'대표 연락처를 변경했습니다.');
 checks.branch_admin_owns_contact_scope=scoped.status===404&&
  await admin.locator('#branch-list button').count()===1&&own.status()===200&&
  own.request().postDataJSON().expected_version==='5'&&(await own.json()).version==='6'&&
  await number(admin).inputValue()==='1600-0000';
 await adminContext.close();await masterContext.close();
 for(const name of required)if(checks[name]!==true)throw Error();
 fs.writeFileSync(path.join(root,'browser-results.json'),JSON.stringify({checks,browser:browser.version()}));
}catch{
 console.error('WORKFORCE_BROWSER_FAILED stage='+stage);
 console.error('WORKFORCE_DIAGNOSTIC='+JSON.stringify(checks));process.exitCode=1;
}finally{if(releaseHeld)releaseHeld();if(browser)await browser.close();}})();
