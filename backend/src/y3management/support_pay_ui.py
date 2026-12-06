"""Manage cross-branch class compensation in exact won under current Trainer Home scope."""

SUPPORT_PAY_PAGE = """<!doctype html><html lang="ko"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>지원 수업 보상</title>
<link rel="stylesheet" href="/members.css"><main><a href="/account">내 계정</a>
<h1>지원 수업 보상</h1>
<form id="filters"><label>트레이너 <select id="trainer" required></select></label>
<label>수업 월 <input id="month" type="month" required></label><button>조회</button></form>
<ul id="classes"></ul><button id="prev">이전</button><button id="next">다음</button>
<section id="selection" hidden><h2>선택한 지원 수업</h2><p id="selected"></p>
<form id="pay"><label>보상 금액 (원) <input id="amount" type="text" inputmode="numeric"
 pattern="0|[1-9][0-9]*" required></label><label>사유 <input id="reason" maxlength="200"></label>
<p>0원으로 확정하거나 기존 금액을 수정할 때는 사유를 입력하세요.</p>
<button id="save">금액 저장</button></form>
<h3>입력·정정 이력</h3><ul id="changes"></ul><button id="more" hidden>이전 이력 더 보기</button>
</section><p id="message" role="status"></p>
<section id="open" hidden><h2>결과 확인 중인 요청</h2><ul id="requests"></ul>
<form id="retry" hidden><p id="retry-target"></p><label>처음 입력한 금액 (원)
<input id="retry-amount" inputmode="numeric" pattern="0|[1-9][0-9]*" required></label>
<label>처음 입력한 사유 <input id="retry-reason" maxlength="200"></label>
<button>같은 요청 다시 제출</button></form></section>
</main><script src="/support-pay.js"></script></html>"""

SUPPORT_PAY_SCRIPT = r"""'use strict';
const $=id=>document.getElementById(id),base='/api/v1/admin/support-pay/trainers';
let owner=null,busy=false,invalid=false,offset=0,more=false,selection=null,historyOffset=0;
let waiting=[],locked=false,retry=null;
const key=()=> 'support-amount:'+owner.scope;
async function json(url,options){
 const r=await fetch(url,options),data=await r.json();
 if(!r.ok){const e=Error();e.status=r.status;e.detail=data.detail;throw e;}return data;}
function scope(me){const admin=me.roles.find(r=>r.role==='ADMIN');
 return admin&&JSON.stringify([me.account_id,me.organization_id,admin.scope,admin.branch_id]);}
function clearChoice(){
 selection=null;$('selection').hidden=true;$('selected').textContent='';$('amount').value='';
 $('reason').value='';$('changes').replaceChildren();$('more').hidden=true;historyOffset=0;}
function clear(){clearChoice();$('classes').replaceChildren();more=false;}
function invalidate(){invalid=true;closeRetry();clear();waiting=[];owner=null;
 $('trainer').replaceChildren();
 $('message').textContent='권한이 변경되었습니다. 페이지를 다시 열어 주세요.';controls();}
async function actor(){if(invalid)throw Error();
 const before=scope(await json('/api/v1/auth/me'));
 const csrf=await json('/api/v1/auth/csrf',{headers:{'X-Y3-Client':'support-pay'}});
 const user=await json('/api/v1/auth/me'),stamp=scope(user);
 if(!stamp||stamp!==before||(owner&&(owner.scope!==stamp||owner.csrf!==csrf.csrf_token))){
 invalidate();throw Error();}owner={id:user.account_id,scope:stamp,csrf:csrf.csrf_token};}
async function api(path,body){
 const options={headers:{'X-Y3-Expected-Actor':owner.id}};
 if(body){options.method='POST';options.headers['X-CSRF-Token']=owner.csrf;
 options.headers['Content-Type']='application/json';options.body=JSON.stringify(body);}
 return json(base+path,options);}
function persist(){if(waiting.length)sessionStorage.setItem(key(),JSON.stringify(waiting));
 else sessionStorage.removeItem(key());}
function closeRetry(){retry=null;$('retry').hidden=true;$('retry-amount').value='';
 $('retry-reason').value='';$('retry-target').textContent='';}
function forget(op){waiting=waiting.filter(w=>w.op!==op);if(retry?.op===op)closeRetry();persist();}
async function fingerprint(op,won,reason){
 const data=new TextEncoder().encode(JSON.stringify([op,won,reason]));
 const digest=await crypto.subtle.digest('SHA-256',data);
 return Array.from(new Uint8Array(digest),x=>x.toString(16).padStart(2,'0')).join('');}
function controls(){
 locked=busy||invalid||!owner;
 for(const item of $('filters').elements)item.disabled=locked;
 for(const item of $('pay').elements)item.disabled=locked;
 for(const item of $('retry').elements)item.disabled=locked;
 for(const button of $('classes').querySelectorAll('button'))button.disabled=locked;
 $('prev').disabled=locked||offset===0;$('next').disabled=locked||!more;
 $('more').disabled=locked;$('open').hidden=waiting.length===0;$('requests').replaceChildren();
 const reasonNeeded=selection&&($('amount').value==='0'||selection.version>0);
 $('reason').required=!!reasonNeeded;
 $('save').disabled=locked||!selection||selection.status==='cancelled'||
  selection.amount_won===$('amount').value||!$('amount').validity.valid||
  (!!reasonNeeded&&!$('reason').value.trim());
 for(const w of waiting){const li=document.createElement('li'),b=document.createElement('button');
  b.textContent='수업 '+w.session+' · 결과 확인';b.disabled=locked;b.dataset.operation=w.op;
  b.onclick=()=>action(async()=>{try{
   closeRetry();
   const q=new URLSearchParams({session_id:w.session,expected_version:w.version});
   const result=await api('/'+w.trainer+'/operations/'+w.op+'/status?'+q);
   await actor();
   if(result.status==='pending'){
    retry=w;$('retry-target').textContent='수업 '+w.session;$('retry').hidden=false;
    $('message').textContent='아직 반영되지 않았습니다. 다시 확인하거나 같은 요청을 제출하세요.';
   }else{forget(w.op);await list();$('message').textContent=result.status==='recorded'?
    '이전 요청으로 저장되었습니다.':'수업 상태가 변경되어 이전 요청은 반영될 수 없습니다.';}}
   catch(e){if(e.status!==404)throw e;clear();closeRetry();
    $('message').textContent='현재 범위에서 확인할 수 없습니다. 다시 조회해 주세요.';}});
  li.append(b);$('requests').append(li);}
}
async function action(fn){if(busy||invalid)return;busy=true;controls();
 try{await actor();await fn();}
 catch(e){if(e.status===401||e.status===403||e.detail==='actor_changed')invalidate();
 else if(e.status===413){
  $('message').textContent='요청 크기를 초과했습니다. 입력을 줄여 다시 저장하세요.';}
 else if(!invalid){clear();$('message').textContent=e.detail==='settlement_finalized'?
 '확정된 정산월입니다. 정산 확정 해제 후 수정해 주세요.':
 e.status===409?'수업 또는 금액이 변경되었습니다. 다시 조회해 주세요.':
 '결과를 확인할 수 없습니다. 다시 조회해 주세요.';}}
 finally{busy=false;controls();}}
const status=r=>r.status==='cancelled'?'취소됨':r.status==='pending'?'미입력':r.amount_won+'원';
const describe=r=>r.slot_start.slice(0,16).replace('T',' ')+' · 수업 '+r.id+
 ' · 회원 '+r.member_id+' · 수행 지점 '+r.performed_branch+' · '+status(r);
const path=()=>'/'+$('trainer').value+'/sessions';
async function list(){clear();
 if(!$('trainer').value||!$('month').value)return;
 const qs=new URLSearchParams({month:$('month').value+'-01',offset,limit:26});
 const rows=await api(path()+'?'+qs);await actor();
 for(const row of rows.slice(0,25)){
  const li=document.createElement('li'),b=document.createElement('button');
  b.textContent=describe(row);b.dataset.session=row.id;b.onclick=()=>action(async()=>{
   clearChoice();selection=row;await history();$('selected').textContent=describe(row);
   $('selection').hidden=false;$('amount').value=row.amount_won??'';$('reason').value='';
   $('pay').hidden=row.status==='cancelled';});li.append(b);$('classes').append(li);}
 more=rows.length>25;if(!rows.length)$('classes').textContent='해당 월의 지원 수업이 없습니다.';}
async function history(){
 const qs=new URLSearchParams({offset:historyOffset,limit:26});
 const rows=await api(path()+'/'+selection.id+'/history?'+qs);await actor();
 for(const r of rows.slice(0,25)){const li=document.createElement('li');
  li.textContent=r.recorded_at.slice(0,19).replace('T',' ')+' · '+(r.before_won??'미입력')+' → '+
  r.amount_won+'원 · '+r.actor_role+' '+r.actor_id+(r.reason?' · '+r.reason:'');
  $('changes').append(li);}
 historyOffset+=Math.min(25,rows.length);$('more').hidden=rows.length<=25;}
$('filters').onsubmit=e=>{e.preventDefault();action(async()=>{offset=0;
 $('message').textContent='';await list();});};
for(const id of ['trainer','month'])$(id).onchange=()=>{offset=0;clear();controls();};
$('prev').onclick=()=>action(async()=>{offset=Math.max(0,offset-25);await list();});
$('next').onclick=()=>action(async()=>{offset+=25;await list();});
$('more').onclick=()=>action(history);$('amount').oninput=controls;$('reason').oninput=controls;
async function send(w,won,reason,resubmitting=false){
 try{await api('/'+w.trainer+'/sessions/'+w.session,
  {operation_id:w.op,expected_version:w.version,amount_won:won,reason});}
 catch(e){if(e.status===413||(!resubmitting&&[400,401,403,404,409,422].includes(e.status))){
   forget(w.op);}throw e;}
 await actor();forget(w.op);await list();
 $('message').textContent='지원 수업 보상 금액을 저장했습니다.';}
$('pay').onsubmit=e=>{e.preventDefault();if(!selection||locked)return;
 const session=selection.id,trainer=$('trainer').value,version=selection.version;
 const won=$('amount').value,reason=$('reason').value.trim();
 action(async()=>{closeRetry();const op=crypto.randomUUID();
  const w={op,session,trainer,version,digest:await fingerprint(op,won,reason)};
  waiting.push(w);persist();await send(w,won,reason);});};
$('retry').onsubmit=e=>{e.preventDefault();if(!retry||locked)return;
 const w=retry,won=$('retry-amount').value,reason=$('retry-reason').value.trim();
 action(async()=>{if(await fingerprint(w.op,won,reason)!==w.digest){
  $('message').textContent='처음 제출한 금액과 사유를 입력해 주세요.';return;}
  await send(w,won,reason,true);});};
window.addEventListener('pagehide',()=>{clear();$('requests').replaceChildren();});
window.addEventListener('pageshow',e=>{if(e.persisted)location.reload();});
controls();action(async()=>{let start=0;
 while(true){const page=await api('?offset='+start+'&limit=100');await actor();
 for(const t of page.items)$('trainer').add(new Option(t.name+' · '+t.id,t.id));
 start+=page.items.length;if(!page.items.length||start>=page.total)break;}
 $('month').value=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Seoul',year:'numeric',
 month:'2-digit'}).format(new Date());
 waiting=JSON.parse(sessionStorage.getItem(key())||'[]');await list();
});"""
