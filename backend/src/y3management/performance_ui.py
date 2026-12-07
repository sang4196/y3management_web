"""Admin entry of non-class additional performance by its Korean occurrence date."""

PERFORMANCE_PAGE = """<!doctype html><html lang="ko"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>추가실적 등록</title>
<link rel="stylesheet" href="/members.css">
<main id="additional-performances"><a href="/account">내 계정</a><h1>추가실적 등록</h1>
<label>트레이너 <select id="trainer" required></select></label>
<form id="entry"><label>발생일 <input id="day" type="date" required></label>
<label>내용 <input id="description" required></label>
<label>지급 금액 (원) <input id="amount" inputmode="numeric" pattern="[1-9][0-9]*" required></label>
<section id="confirm" hidden><h2>발생 당시 소속 확인</h2>
<label>발생 구간 <select id="interval"></select></label>
<button type="button" id="hold">잘 모르겠습니다 · 등록 보류</button></section>
<button id="save">등록</button></form><p id="message" role="status"></p>
<section id="uncertain" hidden><h2>처리 결과 확인</h2><ul id="requests"></ul></section>
<h2>등록 내역</h2><form id="filter"><label>발생 월 <input id="month" type="month" required></label>
<button>조회</button></form><ul id="records"></ul><button id="prev">이전</button>
<button id="next">다음</button></main><script src="/additional-performances.js"></script></html>"""

PERFORMANCE_SCRIPT = r"""'use strict';
const $=id=>document.getElementById(id),base='/api/v1/admin/additional-performances/trainers';
const formatter=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Seoul',year:'numeric',
 month:'2-digit',day:'2-digit'});
let owner=null,busy=false,invalid=false,op=null,waiting=[],offset=0,more=false;
const key=()=>'additional-performance:'+owner.stamp;
async function json(url,options){const r=await fetch(url,options),d=await r.json();
 if(!r.ok){const e=Error();e.status=r.status;e.detail=d.detail;throw e;}return d;}
function scope(u){const a=u.roles.find(r=>r.role==='ADMIN');
 return a&&JSON.stringify([u.account_id,u.organization_id,a.scope,a.branch_id]);}
function reset(){op=null;$('interval').replaceChildren();$('confirm').hidden=true;}
function clear(){reset();$('records').replaceChildren();$('description').value='';
 $('amount').value='';
 $('message').textContent='';more=false;}
function invalidate(){clear();invalid=true;waiting=[];owner=null;$('trainer').replaceChildren();
 $('message').textContent='권한이 변경되었습니다. 다시 로그인해 주세요.';}
async function actor(){const before=scope(await json('/api/v1/auth/me'));
 const csrf=await json('/api/v1/auth/csrf',{headers:{'X-Y3-Client':'additional-performances'}});
 const u=await json('/api/v1/auth/me'),stamp=scope(u);
 if(!stamp||stamp!==before||(owner&&(owner.stamp!==stamp||owner.csrf!==csrf.csrf_token))){
 invalidate();throw Error();}owner={id:u.account_id,stamp,csrf:csrf.csrf_token};}
async function api(path,body){const o={headers:{'X-Y3-Expected-Actor':owner.id}};
 if(body){o.method='POST';o.headers['X-CSRF-Token']=owner.csrf;
 o.headers['Content-Type']='application/json';o.body=JSON.stringify(body);}
 return json(base+path,o);}
function persist(){if(waiting.length)sessionStorage.setItem(key(),JSON.stringify(waiting));
 else sessionStorage.removeItem(key());}
function forget(id){waiting=waiting.filter(w=>w.op!==id);persist();}
function describe(r){return r.occurred_on+' · '+r.description+' · '+r.amount_won+'원 · 비용 지점 '+
 r.cost_branch_name+' · 기록 '+r.id;}
function controls(){const locked=busy||invalid||!owner;
 $('trainer').disabled=locked;
 for(const f of [$('entry'),$('filter')])for(const x of f.elements)x.disabled=locked;
 $('interval').required=!$('confirm').hidden;
 $('save').disabled=locked||!$('trainer').value||waiting.some(w=>w.trainer===$('trainer').value)||
  !$('description').value.trim()||
 !$('entry').checkValidity();
 $('save').textContent=$('confirm').hidden?'등록':'선택한 구간으로 등록';
 $('prev').disabled=locked||offset===0;$('next').disabled=locked||!more;
 $('uncertain').hidden=!waiting.length;$('requests').replaceChildren();
 for(const w of waiting){const li=document.createElement('li');li.append('요청 '+w.op+' ');
  for(const close of [false,true]){const b=document.createElement('button');b.disabled=locked;
   b.textContent=close?'미처리 요청 종료':'결과 조회';b.dataset.operation=w.op;
   b.onclick=()=>action(async()=>{let result;
    try{result=await api('/'+w.trainer+'/operations/'+w.op+(close?'/close':''),close?{}:null);}
    catch(e){if(e.status===410){forget(w.op);$('message').textContent='종료된 요청입니다.';return;}
     if(e.status===404){$('message').textContent='현재 확인할 수 없습니다. 다시 조회하거나 '+
      '미처리 요청을 종료하세요.';return;}throw e;}
    await actor();forget(w.op);await records();
    $('message').textContent=close&&result.status==='closed'?'미처리 요청을 종료했습니다.':
     '등록 확인 · '+describe(close?result.receipt:result);});li.append(b);}
  $('requests').append(li);}}
async function action(f){if(busy||invalid)return;busy=true;controls();
 try{await actor();await f();}catch(e){
  if([401,403].includes(e.status)||e.detail==='actor_changed')invalidate();
  else if(!invalid){if(e.status===404)clear();
   const errors={settlement_finalized:'확정된 월입니다. 정산 확정 해제 후 등록하세요.',
    history_unconfirmed:'해당 날짜의 소속을 입증할 수 없어 등록을 보류했습니다.',
    future_performance:'미래 날짜에는 등록할 수 없습니다.',
    invalid_request:e.status===413?'요청 크기를 초과했습니다.':'발생일, 내용과 금액을 확인하세요.'};
   $('message').textContent=errors[e.detail]||'결과를 확인할 수 없습니다. 다시 조회하세요.';}}
 finally{busy=false;controls();}}
async function records(){const t=$('trainer').value,m=$('month').value;
 $('records').replaceChildren();more=false;if(!t||!m)return;
 const rows=await api('/'+t+'/records?'+new URLSearchParams({month:m+'-01',offset,limit:26}));
 await actor();for(const r of rows.slice(0,25)){const li=document.createElement('li');
  li.textContent=describe(r);li.dataset.record=r.id;$('records').append(li);}
 more=rows.length>25;if(!rows.length)$('records').textContent='해당 월의 등록 내역이 없습니다.';}
const clock=v=>v.slice(11,16);
function options(rows){$('interval').replaceChildren(new Option('발생 구간을 선택하세요',''));
 for(const [i,r] of rows.entries()){
  const position=rows.length===1?(r.start_kind==='legacy_observation'?'소속 확인 이후':
   r.start_kind==='registered'?'트레이너 등록 이후':'지점 이동 이후'):
   i===0?'첫 이동 전':i===rows.length-1?i+'번째 이동 후':i+'번째 이동 후 · '+(i+1)+'번째 이동 전';
  $('interval').add(new Option(position+' · '+r.branch_name+' ('+clock(r.begin)+'~'+
   (r.begin.slice(0,10)!==r.end.slice(0,10)?'다음 날 ':'')+clock(r.end)+')',r.key));}
 $('confirm').hidden=false;$('message').textContent='발생한 구간을 확인하세요. 모르면 보류하세요.';}
$('entry').onsubmit=e=>{e.preventDefault();const t=$('trainer').value;
 const id=op||crypto.randomUUID(),body={operation_id:id,occurred_on:$('day').value,
  description:$('description').value.trim(),amount_won:$('amount').value,
  choice:$('confirm').hidden?null:$('interval').value};
 action(async()=>{op=id;waiting.push({op:id,trainer:t});persist();
  let result;try{result=await api('/'+t+'/records',body);}
  catch(e){if([400,401,403,404,409,410,413,422].includes(e.status))forget(id);
   reset();throw e;}
  await actor();forget(id);
  if(result.status==='home_choice_required'){options(result.options);return;}
  clear();$('month').value=result.receipt.occurred_on.slice(0,7);offset=0;await records();
  $('message').textContent='추가실적을 등록했습니다. '+describe(result.receipt);});};
$('hold').onclick=()=>{reset();$('message').textContent='등록을 보류했습니다.';controls();};
for(const id of ['day','description','amount'])$(id).oninput=()=>{reset();controls();};
$('interval').onchange=controls;
$('trainer').onchange=()=>{clear();offset=0;action(records);};
$('filter').onsubmit=e=>{e.preventDefault();offset=0;action(records);};
$('prev').onclick=()=>{offset=Math.max(0,offset-25);action(records);};
$('next').onclick=()=>{offset+=25;action(records);};
window.addEventListener('pagehide',()=>{clear();$('requests').replaceChildren();});
window.addEventListener('pageshow',e=>{if(e.persisted)location.reload();});
controls();action(async()=>{let start=0;while(true){
 const page=await api('?offset='+start+'&limit=100');await actor();
 for(const t of page.items)$('trainer').add(new Option(t.name+' · '+t.id,t.id));
 start+=page.items.length;if(!page.items.length||start>=page.total)break;}
 const today=formatter.format(new Date());$('day').max=today;$('day').value=today;
 $('month').value=today.slice(0,7);waiting=JSON.parse(sessionStorage.getItem(key())||'[]');
 await records();});"""
