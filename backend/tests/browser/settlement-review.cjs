'use strict';
const fs=require('fs'),path=require('path'),R=process.env.Y3_BROWSER_RUN;
const checks={},required=JSON.parse(fs.readFileSync(path.join(R,'required-checks.json')));
let stage='start';
(async()=>{let browser;try{
 const {chromium}=require(path.join(R,'playwright-core'));
 const cfg=JSON.parse(fs.readFileSync(path.join(R,'input.json')));
 browser=await chromium.launch({executablePath:path.join(R,'browser-binaries/chrome'),headless:true,
  chromiumSandbox:true,args:['--no-proxy-server','--disable-background-networking']});
 const ctx=await browser.newContext({ignoreHTTPSErrors:false,viewport:{width:390,height:844}});
 const p=await ctx.newPage();
 stage='login';await p.goto(cfg.origin+'/login');await p.locator('#identifier').fill('master.test');
 await p.locator('#password').fill(cfg.masterPassword);await p.locator('#password-form button').click();
 await p.locator('#settlement-link').click();await p.waitForURL('**/settlement-components');
 const find=p.locator('#select-month button');
 async function show(){
  await p.waitForFunction(()=>!document.querySelector('#select-month button').disabled);
  await p.locator('#trainer').selectOption(cfg.trainer);await p.locator('#month').fill(cfg.month);
  await find.click();
  await p.waitForFunction(t=>!document.querySelector('#select-month button').disabled&&
   document.querySelector('#title').textContent.includes(t),cfg.trainer);
 }
 async function command(route,body){
  return p.evaluate(async({route,body})=>{
   const u=await(await fetch('/api/v1/auth/me')).json();
   const csrf=await(await fetch('/api/v1/auth/csrf',{headers:{'X-Y3-Client':'review-browser'}})).json();
   const result=await fetch('/api/v1'+route,{method:'POST',headers:{'Content-Type':'application/json',
    'X-Y3-Expected-Actor':u.account_id,'X-CSRF-Token':csrf.csrf_token},
    body:JSON.stringify({...body,operation_id:crypto.randomUUID()})});
   return result.status;
  },{route,body});
 }
 stage='pending';await show();
 checks.known_subtotal_pending=await p.evaluate(()=>isSecureContext)&&
  (await p.locator('#subtotal').innerText()).includes('2,800,000원')&&
  (await p.locator('#lines').innerText()).includes('미입력 1건')&&
  (await p.locator('#total').innerText()).includes('산출 전');
 stage='rate';const rate=p.locator('#items details').filter({hasText:cfg.rate});
 const fixed=p.locator('#items details').filter({hasText:cfg.fixed});
 const hidden=await rate.locator('p').isHidden();await rate.locator('summary').focus();
 await rate.locator('summary').press('Enter');
 checks.rate_basis_registered=hidden&&await rate.locator('p').isVisible()&&
  (await rate.innerText()).includes('발급 당시 120,001원 ÷ 5회 × 수업 등록 당시 50%')&&
  (await rate.innerText()).includes('1,000원 단위 올림 · 확정 수당 13,000원')&&
  await fixed.locator('p').isHidden();
 stage='fixed';await fixed.locator('summary').click();
 checks.fixed_basis_private=(await fixed.locator('p').innerText())==='수업 등록 당시 고정액 12,001원 · 확정 수당 12,001원'&&
  !(await p.locator('main').innerText()).includes(cfg.member);
 const pay='/admin/support-pay/trainers/'+cfg.trainer+'/sessions/'+cfg.support;
 stage='zero';if(await command(pay,{expected_version:0,amount_won:'0',reason:'가상 명시 0원'})!==200)throw Error();
 await show();checks.explicit_zero_unfinalized=(await p.locator('#total').innerText())==='미확정 계산 합계 · 2,800,000원'&&
  (await p.locator('#lines').innerText()).includes('입력 1건 · 0원 · 미입력 0건');
 stage='large';const large='9'.repeat(7600);
 if(await command(pay,{expected_version:1,amount_won:large,reason:'가상 금액 변경'})!==200)throw Error();
 await show();checks.exact_large_won=(await p.locator('#total').innerText())===
  '미확정 계산 합계 · '+(BigInt(large)+2800000n).toLocaleString('en-US')+'원';
 checks.mobile_long_name_and_won=await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)&&
  (await p.locator('#title').innerText()).includes('X'.repeat(200));
 stage='cancelled';if(await command('/admin/training-cancellations/sessions/'+cfg.support,{reason:'가상 취소'})!==200)throw Error();
 await show();checks.cancelled_removed=(await p.locator('#total').innerText())==='미확정 계산 합계 · 2,800,000원'&&
  (await p.locator('#lines').innerText()).includes('입력 0건 · 0원 · 미입력 0건');
 for(const k of required)if(checks[k]!==true)throw Error();
 fs.writeFileSync(path.join(R,'browser-results.json'),JSON.stringify({checks,browser:browser.version()}));
}catch{console.error('WORKFORCE_BROWSER_FAILED stage='+stage);console.error('WORKFORCE_DIAGNOSTIC='+JSON.stringify(checks));process.exitCode=1;}
finally{if(browser)await browser.close();}})();
