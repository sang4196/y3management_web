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
 stage='closing';await p.locator('#trainer').selectOption(cfg.close_trainer);
 await p.locator('#month').fill(cfg.close_month);await find.click();
 const open=p.locator('#open-closing'),accept=p.locator('#accept-close'),seal=p.locator('#confirm-close');
 await open.click();await p.locator('#closing-items li').first().waitFor();
 checks.closing_whole_cost_and_explicit=(await p.locator('#closing-items').innerText()).includes('비용 지점 가상 지점 ('+cfg.cost_home+')')&&
  (await p.locator('#closing-amount').innerText()).includes('110,000원')&&await seal.isDisabled();
 // Add a manual override equal to the general salary. Review must force a second acknowledgement.
 const basePath='/admin/monthly-base/trainers/'+cfg.close_trainer+'/'+cfg.close_month;
 const state=await p.evaluate(async path=>{const u=await(await fetch('/api/v1/auth/me')).json();
 return (await fetch('/api/v1'+path,{headers:{'X-Y3-Expected-Actor':u.account_id}})).json();},basePath);
 if(await command(basePath,{kind:'set',expected_revision:state.revision,expected_basis:state.basis,
      amount_won:'110000',reason:'가상 같은 금액 지정'})!==200)throw Error();
 await accept.check();await seal.click();
 await p.waitForFunction(()=>document.querySelector('#closing-status').textContent.includes('다시 확인'));
 checks.stale_cost_reapproval=await seal.isDisabled()&&(await p.locator('#closing-items').innerText()).includes('월별 지정')&&
   await p.locator('#payments').isHidden()&&!(await p.locator('#lines').textContent())&&
   !(await p.locator('#subtotal').textContent())&&!(await p.locator('#total').textContent());
 stage='close-ack';let op;
 const url='**/settlement-components/trainers/'+cfg.close_trainer+'/'+cfg.close_month+'/closing';
 await p.route(url,async route=>{if(route.request().method()!=='POST')return route.continue();
   op=route.request().postDataJSON().operation_id;const r=await route.fetch();if(r.status()!==200)throw Error();
   await route.abort('failed');},{times:1});
 await accept.check();await seal.click();
 await p.waitForFunction(()=>document.querySelector('#closing-status').textContent.includes('아직 확인'));
 await p.reload();await p.waitForFunction(()=>document.querySelector('#closing-title').textContent.includes('확정본'));
 checks.unknown_recovered_original=(await p.locator('#closing-status').innerText()).includes(op)&&
   (await p.locator('#closing-amount').innerText()).includes('110,000원')&&await seal.isHidden();
 await find.click();await open.click();await p.locator('#closing-items li').first().waitFor();
 checks.original_from_normal_entry=(await p.locator('#closing-title').innerText()).includes('확정본')&&
   (await p.locator('#closing-status').innerText()).includes(op)&&await accept.isHidden();
 for(const k of required)if(checks[k]!==true)throw Error();
 fs.writeFileSync(path.join(R,'browser-results.json'),JSON.stringify({checks,browser:browser.version()}));
}catch{console.error('WORKFORCE_BROWSER_FAILED stage='+stage);console.error('WORKFORCE_DIAGNOSTIC='+JSON.stringify(checks));process.exitCode=1;}
finally{if(browser)await browser.close();}})();
