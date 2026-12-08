"""Manage one Trainer's monthly base exception under current Home scope."""

MONTHLY_BASE_PAGE = """<!doctype html><html lang="ko"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>월별 기본급</title>
<link rel="stylesheet" href="/members.css"><main id="monthly-base"><a href="/account">내 계정</a>
<h1>월별 기본급</h1><form id="find"><label>트레이너 <select id="trainer" required></select></label>
<label>적용 월 <input id="month" type="month" required></label><button>조회</button></form>
<section id="current" hidden><h2>선택한 월</h2><p id="selected"></p><p id="general"></p>
<p id="applied"></p><p id="manual"></p><p id="base-gate"></p>
<form id="change"><label>처리 방법
<select id="kind"></select></label><section id="pay-field"><label>월별 기본급 (원)
<input id="amount" type="text" inputmode="numeric" pattern="0|[1-9][0-9]*"></label></section>
<label>사유 <input id="reason" required></label><button id="submit">저장</button></form>
<h3>월별 변경 이력</h3><ul id="history"></ul><button id="more" hidden>이전 이력 더 보기</button>
</section><p id="message" role="status"></p><section id="unknown" hidden><h2>처리 결과 확인</h2>
<ul id="requests"></ul></section></main><script src="/monthly-base.js"></script></html>"""

MONTHLY_BASE_SCRIPT = r"""'use strict';
const $=id=>document.getElementById(id),base='/api/v1/admin/monthly-base/trainers';
const label={set:'월별 기본급 지정',edit:'월별 금액 수정',release:'월별 지정 해제'};
let owner=null,busy=false,invalid=false,state=null,offset=0,waiting=[];
const key=()=>'monthly-base:'+owner.scope;
async function json(url,opt){const r=await fetch(url,opt),d=await r.json();
 if(!r.ok){const e=Error();e.status=r.status;e.detail=d.detail;throw e;}return d;}
function scope(u){const admin=u.roles.find(r=>r.role==='ADMIN');
 return admin&&JSON.stringify([u.account_id,u.organization_id,admin.scope,admin.branch_id]);}
function clear(){state=null;offset=0;$('current').hidden=true;$('kind').replaceChildren();
 for(const id of ['selected','general','manual','applied','base-gate','history','message'])
  $(id).replaceChildren();
 $('more').hidden=true;$('amount').value='';$('reason').value='';}
function invalidate(){clear();invalid=true;owner=null;waiting=[];$('trainer').replaceChildren();
 $('message').textContent='현재 관리 권한을 다시 확인해 주세요.';}
async function actor(){const before=scope(await json('/api/v1/auth/me'));
 const csrf=await json('/api/v1/auth/csrf',{headers:{'X-Y3-Client':'monthly-base'}});
 const u=await json('/api/v1/auth/me'),stamp=scope(u);
 if(!stamp||before!==stamp||(owner&&(owner.scope!==stamp||owner.csrf!==csrf.csrf_token))){
 invalidate();throw Error();}owner={id:u.account_id,scope:stamp,csrf:csrf.csrf_token};}
async function api(path,body){const opt={headers:{'X-Y3-Expected-Actor':owner.id}};
 if(body){opt.method='POST';opt.headers['Content-Type']='application/json';
 opt.headers['X-CSRF-Token']=owner.csrf;opt.body=JSON.stringify(body);}
 return json(base+path,opt);}
const path=(t,m)=>'/'+t+'/'+m;
const won=v=>v===null?'미지정':v+'원';
async function trainers(){const selected=$('trainer').value,items=[];let start=0;
 while(true){const page=await api('?offset='+start+'&limit=100');items.push(...page.items);
  start+=page.items.length;if(!page.items.length||start>=page.total)break;}
 await actor();$('trainer').replaceChildren();
 for(const t of items)$('trainer').add(new Option(t.name+' · '+t.id,t.id));
 if(items.some(t=>t.id===selected))$('trainer').value=selected;
 else if(selected)clear();}
function persist(){if(waiting.length)sessionStorage.setItem(key(),JSON.stringify(waiting));
 else sessionStorage.removeItem(key());}
function forget(id){waiting=waiting.filter(x=>x.id!==id);persist();}
function controls(){const locked=busy||invalid||!owner;
 for(const form of [$('find'),$('change')])for(const elem of form.elements)elem.disabled=locked;
 const release=$('kind').value==='release';$('pay-field').hidden=release;
 $('amount').disabled=locked||release;$('amount').required=!release;
 const t=$('trainer').value,m=$('month').value;
 $('submit').disabled=locked||!state||state.status==='FINALIZED'||!$('kind').value||
  !t||waiting.some(w=>w.t===t&&w.m===m)||!$('reason').value.trim()||
  (!release&&(!$('amount').validity.valid||$('kind').value==='edit'&&$('amount').value===state.manual_won));
 $('more').disabled=locked;$('unknown').hidden=!waiting.length;$('requests').replaceChildren();
 for(const w of waiting){const li=document.createElement('li');li.append(w.m+' · 요청 '+w.id+' ');
  for(const stop of [false,true]){const b=document.createElement('button');b.disabled=locked;
   b.textContent=stop?'미처리 요청 종료':'결과 조회';b.dataset.operation=w.id;
   b.onclick=()=>run(async()=>{let result;
    try{result=await api(path(w.t,w.m)+'/operations/'+w.id+(stop?'/close':''),stop?{}:null);}
    catch(e){if(e.status===410){forget(w.id);$('message').textContent='종료된 요청입니다.';return;}
     if(e.status===404){clear();await trainers();
      $('message').textContent='아직 확인할 수 없습니다. 다시 조회하거나 미처리 요청을 종료하세요.';
      return;}throw e;}
    await actor();forget(w.id);await load();
    $('message').textContent=stop&&result.status==='closed'?'미처리 요청을 종료했습니다.':
     '저장 확인 · '+label[(stop?result.receipt:result).kind];});li.append(b);}
  $('requests').append(li);}}
async function run(fn){if(busy||invalid)return;busy=true;controls();
 try{await actor();await fn();}catch(e){if(e.status===401||e.status===403||
  e.detail==='actor_changed')
  invalidate();else if(!invalid){clear();if(e.status===404)
   try{await trainers();}catch{invalidate();}
  const msg={settlement_finalized:'확정된 월입니다. 정산 확정 해제 후 변경하세요.',
   monthly_base_changed:'월별 금액 또는 일반 일정이 변경되었습니다. 다시 조회하세요.',
   settlement_basis_missing:'이 달은 정산 필요 근거를 확인할 수 없습니다.',
   invalid_request:e.status===413?
     '요청 크기를 초과했습니다.':'대상 월, 원 단위 금액과 사유를 확인하세요.'};
  if(!invalid)$('message').textContent=msg[e.detail]||
   '결과를 확인할 수 없습니다. 다시 조회하세요.';}}
 finally{busy=false;controls();}}
async function history(){const qs=new URLSearchParams({offset,limit:26});
 const rows=await api(path(state.trainer_id,state.month.slice(0,7))+'/history?'+qs);await actor();
 for(const item of rows.slice(0,25)){const li=document.createElement('li');
  li.textContent=item.recorded_at.slice(0,19).replace('T',' ')+' · '+label[item.kind]+
   ' · 월 적용 '+won(item.applied_before)+' → '+won(item.applied_after)+' · '+item.reason+
   ' · 처리자 '+item.actor_id;$('history').append(li);}
 offset+=Math.min(rows.length,25);$('more').hidden=rows.length<=25;}
async function load(){clear();const t=$('trainer').value,m=$('month').value;if(!t||!m)return;
 const r=await api(path(t,m));await actor();state=r;$('current').hidden=false;
 $('selected').textContent=$('trainer').selectedOptions[0].textContent+' · '+m;
 $('general').textContent=r.status==='FINALIZED'?'정산 확정':
   '일반 일정 · '+(r.general?
    r.general.start_month.slice(0,7)+'부터 '+won(r.general.amount_won):'없음');
 $('manual').textContent='월별 지정 · '+won(r.manual_won);
 $('applied').textContent=r.applied_source==='finalized'?
  '확정 당시 적용액은 확정본에서 확인해야 합니다.':
  '월 적용 기본급 · '+won(r.applied_won)+' ('+
  ({manual:'월별 지정',general:'일반 일정',missing:'금액 미입력'}[r.applied_source])+')';
 const kinds=r.can_set?[r.manual_won===null?'set':'edit',...(r.can_release?['release']:[])]:[];
 let note='';
 if(r.base_input==='input_required')
  note='이 달을 정산하려면 기본급 입력이 필요합니다. 지급액이 없으면 0원과 사유를 입력하세요.';
 if(r.base_input==='released_without_activity')
  note='지정을 해제했고 현재 유효 실적이 없습니다. 이 달을 정산하려면 기본급을 입력하세요.';
 if(r.base_input==='no_evidence')note=r.can_set?
  '준비 근무 등으로 지급할 기본급이 있으면 이 미래 월의 금액과 사유를 지정하세요.':
  '이 달에 적용할 일반 일정이나 정산 필요 근거가 없습니다.';
 $('base-gate').textContent=note;
 for(const k of kinds)$('kind').add(new Option(label[k],k));$('change').hidden=!kinds.length;
 $('amount').value=r.manual_won??'';await history();}
$('find').onsubmit=e=>{e.preventDefault();run(load);};
for(const id of ['trainer','month'])$(id).onchange=()=>{clear();controls();};
$('more').onclick=()=>run(history);
$('kind').onchange=()=>{if($('kind').value==='release')$('amount').value='';
 else $('amount').value=state?.manual_won??'';$('reason').value='';controls();};
$('amount').oninput=controls;$('reason').oninput=controls;
$('change').onsubmit=e=>{e.preventDefault();if(!state||busy||invalid||$('submit').disabled)return;
 const w={id:crypto.randomUUID(),t:state.trainer_id,m:state.month.slice(0,7)};
 const k=$('kind').value,cmd={operation_id:w.id,kind:k,expected_revision:state.revision,
  expected_basis:state.basis,reason:$('reason').value.trim(),amount_won:k==='release'?null:$('amount').value};
 run(async()=>{waiting.push(w);persist();try{await api(path(w.t,w.m),cmd);}
  catch(e){if([400,401,403,404,409,410,413,422].includes(e.status))forget(w.id);throw e;}
  await actor();forget(w.id);await load();$('message').textContent=label[k]+' 완료.';});};
window.addEventListener('pagehide',()=>{clear();$('trainer').replaceChildren();$('requests').replaceChildren();});
window.addEventListener('pageshow',e=>{if(e.persisted)location.reload();});
controls();run(async()=>{await trainers();
 const initial=new URL(location.href).searchParams.get('trainer');
 if(initial)$('trainer').value=initial;
 $('month').value=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Seoul',year:'numeric',
  month:'2-digit'}).format(new Date());waiting=JSON.parse(sessionStorage.getItem(key())||'[]');
 await load();});"""
