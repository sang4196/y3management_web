"""Administrator workflow for correcting a completed PT at its performed branch."""

CANCELLATION_PAGE = """<!doctype html><html lang="ko"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>PT 진행 취소</title>
<link rel="stylesheet" href="/members.css"><main><a href="/account">내 계정</a><h1>PT 진행 취소</h1>
<form id="find"><label>수업 수행 지점 <select id="branch" required></select></label>
<label>수업일 (한국 시간) <input id="day" type="date" required></label>
<button>조회</button></form>
<ul id="sessions"></ul><button id="prev" disabled>이전</button>
<button id="next" disabled>다음</button>
<section id="selected" hidden><h2>취소할 수업</h2><p id="description"></p>
<form id="cancel"><label>취소 사유 <input id="reason" maxlength="200" required></label>
<button id="submit">수업 취소 확정</button><button id="back" type="button">돌아가기</button></form>
</section><p id="message" role="status"></p><button id="check" hidden>이전 취소 결과 확인</button>
<section id="retry" hidden><label>이전 취소 사유 <input id="retry-reason" maxlength="200"></label>
<button id="retry-submit">같은 요청 다시 제출</button></section>
<button id="resume" hidden>수업 목록 다시 조회</button>
<section id="history" hidden><h2>결과 확인 중인 취소 요청</h2><ul id="operations"></ul></section>
</main>
<script src="/training-cancellations.js"></script></html>"""

CANCELLATION_SCRIPT = r"""'use strict';
const $=id=>document.getElementById(id), base='/api/v1/admin/training-cancellations';
let owner=null,invalid=false,busy=false,epoch=0,offset=0,hasNext=false,selected=null,pending=null;
let requests=[];
const key=()=> 'training-cancellation:'+owner.stamp;
function persist(){
 if(requests.length)sessionStorage.setItem(key(),JSON.stringify(requests));
 else sessionStorage.removeItem(key());
}
function showOperations(){
 const ul=$('operations');ul.replaceChildren();$('history').hidden=invalid||!requests.length;
 if(invalid)return;
 for(const request of requests){
  const li=document.createElement('li'),btn=document.createElement('button');
  btn.textContent='수업 코드 '+request.session+' · 취소 결과 확인';
  btn.dataset.operation=request.operation;btn.disabled=busy;btn.onclick=()=>action(async()=>{
   clearSelection();pending=request;$('retry').hidden=true;$('resume').hidden=true;
   await reconcile();});
  li.append(btn);ul.append(li);}
}
function controls(){
 const locked=invalid||busy||!!pending||!owner;
 for(const item of $('find').elements)item.disabled=locked;
 for(const item of $('cancel').elements)item.disabled=locked;
 for(const item of $('sessions').querySelectorAll('button'))item.disabled=locked;
 $('prev').disabled=locked||offset===0;$('next').disabled=locked||!hasNext;
 $('check').hidden=!pending||invalid;$('check').disabled=invalid||busy;
 $('resume').disabled=invalid||busy;$('retry-submit').disabled=invalid||busy;
 showOperations();
}
function clearSelection(){selected=null;$('selected').hidden=true;$('reason').value='';
 $('description').textContent='';}
function reset(){clearSelection();$('sessions').replaceChildren();offset=0;hasNext=false;}
function invalidate(){invalid=true;epoch++;reset();pending=null;owner=null;
 $('branch').replaceChildren();$('retry').hidden=true;$('retry-reason').value='';
 $('resume').hidden=true;
 $('message').textContent='로그인 또는 관리 지점이 변경되었습니다. 페이지를 다시 열어 주세요.';
 controls();}
async function json(url,options){
 const r=await fetch(url,options);const data=await r.json();
 if(!r.ok){const e=Error('request');e.status=r.status;e.detail=data.detail;throw e;}return data;
}
function scope(me){const r=me.roles.find(x=>x.role==='ADMIN');
 return r&&JSON.stringify([me.account_id,me.organization_id,r.scope,r.branch_id]);}
async function actor(){
 if(invalid)throw Error('actor');
 const before=scope(await json('/api/v1/auth/me'));
 const csrf=await json('/api/v1/auth/csrf',{headers:{'X-Y3-Client':'pt-cancellation'}});
 const me=await json('/api/v1/auth/me'),stamp=scope(me);
 if(!stamp||stamp!==before||(owner&&(owner.stamp!==stamp||owner.csrf!==csrf.csrf_token))){
  invalidate();throw Error('actor');}
 if(!owner)owner={id:me.account_id,stamp,csrf:csrf.csrf_token};
}
async function api(path,body){const options={headers:{'X-Y3-Expected-Actor':owner.id}};
 if(body){options.method='POST';options.headers['Content-Type']='application/json';
 options.headers['X-CSRF-Token']=owner.csrf;options.body=JSON.stringify(body);}
 return json(base+path,options);}
function label(row){return row.slot_start.slice(11,16)+' · 수업 코드 '+row.id+
 ' · 회원 코드 '+row.member_id+
 ' · 트레이너 코드 '+row.trainer_id+' · 등록 '+row.recorded_at.slice(0,19).replace('T',' ');}
async function list(){
 const generation=++epoch;clearSelection();$('sessions').replaceChildren();hasNext=false;
 if(!$('branch').value||!$('day').value)return;
 const params=new URLSearchParams({branch:$('branch').value,day:$('day').value,offset,limit:26});
 const rows=await api('/sessions?'+params);await actor();if(generation!==epoch)return;
 for(const row of rows.slice(0,25)){
  const li=document.createElement('li');li.textContent=label(row)+' · ';
  if(row.cancelled)li.append('취소됨');
  else{const button=document.createElement('button');button.type='button';
   button.dataset.session=row.id;button.textContent='취소할 수업 선택';
   button.onclick=()=>{if(busy||pending||invalid)return;selected=row;$('reason').value='';
   $('description').textContent=label(row);$('selected').hidden=false;$('reason').focus();};
   li.append(button);}
  $('sessions').append(li);}
 hasNext=rows.length>25;
 if(!rows.length)$('sessions').textContent='해당 날짜의 수업이 없습니다.';
}
async function action(fn){if(busy||invalid)return;busy=true;controls();
 try{await actor();await fn();}
 catch(e){if(!invalid&&(e.status===401||e.status===403||e.detail==='actor_changed'))invalidate();
  else if(!invalid)$('message').textContent=e.detail==='settlement_finalized'?
  '확정된 정산월입니다. 정산 확정 해제 후 취소해 주세요.':pending?
  '취소 결과를 확인할 수 없습니다. 이전 취소 결과를 확인해 주세요.':
  '처리하지 못했습니다. 다시 조회해 주세요.';}
 finally{busy=false;controls();}}
async function reasonKey(reason,operation){
 const bytes=new TextEncoder().encode(operation+'|'+reason);
 return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),
  n=>n.toString(16).padStart(2,'0')).join('');
}
async function sendPending(reason){
 try{await api('/sessions/'+pending.session,{operation_id:pending.operation,reason});}
 catch(e){if([400,403,404,409,422].includes(e.status)){done();await list();}throw e;}
 await actor();done();await list();$('message').textContent='수업을 취소했습니다.';
}
function done(){requests=requests.filter(r=>r.operation!==pending.operation);persist();pending=null;
 $('retry').hidden=true;$('retry-reason').value='';
 $('resume').hidden=true;clearSelection();}
$('find').onsubmit=e=>{e.preventDefault();action(async()=>{
 offset=0;$('message').textContent='';await list();});};
for(const id of ['branch','day'])$(id).onchange=()=>{epoch++;
 reset();$('message').textContent='';controls();};
$('prev').onclick=()=>action(async()=>{offset=Math.max(0,offset-25);await list();});
$('next').onclick=()=>action(async()=>{offset+=25;await list();});
$('back').onclick=clearSelection;
$('cancel').onsubmit=e=>{e.preventDefault();if(!selected||pending)return;
 const session=selected.id,reason=$('reason').value.trim();
 action(async()=>{const operation=crypto.randomUUID();
  pending={operation,session,fingerprint:await reasonKey(reason,operation)};
  requests.push(pending);persist();controls();
  await sendPending(reason);});};
async function reconcile(){
 let receipt;
 try{receipt=await api('/operations/'+pending.operation);}
 catch(e){if(e.status!==404)throw e;await actor();
  $('resume').hidden=false;$('retry').hidden=false;
  $('retry-reason').value=$('reason').value;
  $('message').textContent='아직 취소 결과가 없습니다. 다시 확인하거나 같은 요청을 제출하세요.';
  return;}
 await actor();
 if(receipt.session_id!==pending.session||receipt.operation_id!==pending.operation)throw Error();
 done();await list();$('message').textContent='이전 요청으로 수업이 취소되었습니다.';
}
$('check').onclick=()=>action(reconcile);
$('retry-submit').onclick=()=>action(async()=>{
 const reason=$('retry-reason').value.trim();
 if(await reasonKey(reason,pending.operation)!==pending.fingerprint){
 $('message').textContent='다시 제출하려면 처음 입력한 취소 사유를 입력해 주세요.';return;}
 await sendPending(reason);});
$('resume').onclick=()=>action(async()=>{
 pending=null;$('resume').hidden=true;$('retry').hidden=true;$('retry-reason').value='';
 await list();
 $('message').textContent='목록 아래에서 이전 취소 요청의 결과를 확인할 수 있습니다.';});
window.addEventListener('pagehide',()=>{epoch++;reset();});
window.addEventListener('pageshow',e=>{if(e.persisted)location.reload();});
controls();action(async()=>{
 let skip=0;
 while(true){const page=await api('/branches?offset='+skip+'&limit=100');await actor();
 for(const b of page.items)$('branch').add(new Option(b.name+' · '+b.code,b.id));
 skip+=page.items.length;if(skip>=page.total||!page.items.length)break;}
 $('day').value=new Intl.DateTimeFormat('sv-SE',
 {timeZone:'Asia/Seoul',dateStyle:'short'}).format(new Date());
 const stored=JSON.parse(sessionStorage.getItem(key())||'[]');
 requests=Array.isArray(stored)?stored:stored?[stored]:[];pending=requests[0]||null;await list();
 if(pending)$('message').textContent='확인할 이전 취소 요청이 있습니다.';
});"""
