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
 for(const key of read('required-checks.json'))if(checks[key]!==true)throw Error();
 fs.writeFileSync(path.join(root,'browser-results.json'),JSON.stringify({checks,browser:browser.version()}));
}catch{console.error('WORKFORCE_BROWSER_FAILED stage='+stage);
 console.error('WORKFORCE_DIAGNOSTIC='+JSON.stringify(checks));process.exitCode=1;}
finally{if(browser)await browser.close();}})();
