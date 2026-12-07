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
<button id="next">다음</button>
<section id="performance-detail" hidden><h2>선택한 실적</h2>
<p id="selected-record"></p><p id="original-record"></p><p id="replacement-status"></p>
<section id="handoff-code" hidden><label>현재 인계번호
<input id="handoff-id" readonly></label></section>
<div id="linked-records"></div><h3>변경 이력</h3><ul id="events"></ul>
<button id="more-events" type="button" hidden>이전 이력 더 보기</button></section>
<h2>수신한 재등록 요청</h2><ul id="offers"></ul>
<button type="button" id="offers-prev">이전 요청</button>
<button type="button" id="offers-next">다음 요청</button>
<button type="button" id="refresh-offers">수신함 새로고침</button>
<form id="amend" hidden><h2 id="action-title">실적 처리</h2>
<label>처리 방법 <select id="kind"></select></label>
<section id="retarget"><label>새 대상 트레이너 <select id="new-trainer"></select></label>
<label>실제 발생일 <input id="new-day" type="date"></label></section>
<section id="reroute"><label>수신 지점 <select id="destination"></select></label></section>
<section id="value-fields"><label>실적 내용 <input id="new-description"></label>
<label>지급 금액 (원) <input id="new-amount" inputmode="numeric"
 pattern="[1-9][0-9]*"></label></section>
<section id="reason-field"><label>변경 사유 <input id="action-reason"></label></section>
<section id="action-confirm" hidden><label>발생 당시 소속 구간
<select id="action-interval"></select>
</label><button type="button" id="hold-action">잘 모르겠습니다 · 처리 보류</button></section>
<button id="apply-action">처리</button>
<button type="button" id="dismiss-action">닫기</button></form>
</main><script src="/additional-performances.js"></script></html>"""

PERFORMANCE_SCRIPT = r"""'use strict';
const $=id=>document.getElementById(id),base='/api/v1/admin/additional-performances/trainers';
const formatter=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Seoul',year:'numeric',
 month:'2-digit',day:'2-digit'});
let owner=null,busy=false,invalid=false,op=null,waiting=[],offset=0,more=false;
let selected=null,offer=null,pendingAction=null,historyOffset=0,offerOffset=0,moreOffers=false;
const trainers=new Map(),branches=new Map();
const key=()=>'additional-performance:'+owner.stamp;
async function json(url,options){const r=await fetch(url,options),d=await r.json();
 if(!r.ok){const e=Error();e.status=r.status;e.detail=d.detail;throw e;}return d;}
function scope(u){const a=u.roles.find(r=>r.role==='ADMIN');
 return a&&JSON.stringify([u.account_id,u.organization_id,a.scope,a.branch_id]);}
function reset(){op=null;$('interval').replaceChildren();$('confirm').hidden=true;}
function clear(){reset();clearManaged();$('records').replaceChildren();$('description').value='';
 $('amount').value='';
 $('message').textContent='';more=false;}
function invalidate(){clear();$('offers').replaceChildren();trainers.clear();branches.clear();
 invalid=true;waiting=[];owner=null;$('trainer').replaceChildren();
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
 amendControls(locked);$('trainer').disabled=locked;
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
    try{const route=w.action?'/actions/':'/operations/';
     result=await api('/'+w.trainer+route+w.op+(close?'/close':''),close?{}:null);}
    catch(e){if(e.status===410){forget(w.op);$('message').textContent='종료된 요청입니다.';return;}
     if(e.status===404){clearManaged();await syncTrainers();
      $('message').textContent='현재 확인할 수 없습니다. 다시 조회하거나 '+
      '미처리 요청을 종료하세요.';return;}throw e;}
    await actor();forget(w.op);clearManaged();await records();if(w.action)await offers();
    $('message').textContent=close&&result.status==='closed'?'미처리 요청을 종료했습니다.':
     w.action?actionResult(close?result.receipt:result):
      '등록 확인 · '+describe(close?result.receipt:result);});li.append(b);}
  $('requests').append(li);}}
async function action(f){if(busy||invalid)return;busy=true;controls();
 try{await actor();await f();}catch(e){
  if([401,403].includes(e.status)||e.detail==='actor_changed')invalidate();
  else if(!invalid){if(e.status===404){clear();
   try{await syncTrainers();await offers();}catch{invalidate();return;}}
   const errors={settlement_finalized:'확정된 월입니다. 정산 확정 해제 후 등록하세요.',
    history_unconfirmed:'해당 날짜의 소속을 입증할 수 없어 등록을 보류했습니다.',
    performance_changed:'이미 변경되거나 취소된 실적입니다. 다시 조회하세요.',
    performance_unchanged:'내용이나 금액을 변경한 뒤 저장하세요.',
    source_unchanged:'원본과 다른 대상, 날짜 또는 실제 발생 구간을 선택하세요.',
    destination_unchanged:'다른 수신 지점을 선택하세요.',
    future_performance:'미래 날짜에는 등록할 수 없습니다.',
    invalid_request:e.status===413?'요청 크기를 초과했습니다.':'발생일, 내용과 금액을 확인하세요.'};
   $('message').textContent=errors[e.detail]||'결과를 확인할 수 없습니다. 다시 조회하세요.';}}
 finally{busy=false;controls();}}
async function records(){const t=$('trainer').value,m=$('month').value;
 $('records').replaceChildren();more=false;if(!t||!m)return;
 const rows=await api('/'+t+'/management?'+new URLSearchParams({month:m+'-01',offset,limit:26}));
 await actor();for(const state of rows.slice(0,25)){
  const r=state.record,li=document.createElement('li');
  const b=document.createElement('button');b.textContent=kindText(state.kind)+' · '+describe(r);
  b.dataset.manage=r.id;b.onclick=()=>action(()=>managed(t,r.id));li.append(b);
  li.dataset.record=r.id;$('records').append(li);}
 more=rows.length>25;if(!rows.length)$('records').textContent='해당 월의 등록 내역이 없습니다.';}
const clock=v=>v.slice(11,16);
function options(rows,id='interval',section='confirm'){
 $(id).replaceChildren(new Option('발생 구간을 선택하세요',''));
 for(const [i,r] of rows.entries()){
  const position=rows.length===1?(r.start_kind==='legacy_observation'?'소속 확인 이후':
   r.start_kind==='registered'?'트레이너 등록 이후':'지점 이동 이후'):
   i===0?'첫 이동 전':i===rows.length-1?i+'번째 이동 후':i+'번째 이동 후 · '+(i+1)+'번째 이동 전';
  $(id).add(new Option(position+' · '+r.branch_name+' ('+clock(r.begin)+'~'+
   (r.begin.slice(0,10)!==r.end.slice(0,10)?'다음 날 ':'')+clock(r.end)+')',r.key));}
 $(section).hidden=false;$('message').textContent='발생한 구간을 확인하세요. 모르면 보류하세요.';}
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
$('filter').onsubmit=e=>{e.preventDefault();clearManaged();offset=0;action(records);};
$('prev').onclick=()=>{offset=Math.max(0,offset-25);action(records);};
$('next').onclick=()=>{offset+=25;action(records);};
window.addEventListener('pagehide',()=>{clear();$('requests').replaceChildren();
 $('offers').replaceChildren();$('trainer').replaceChildren();trainers.clear();branches.clear();});
window.addEventListener('pageshow',e=>{if(e.persisted)location.reload();});
const labels={edit:'내용·금액 수정',cancel:'취소',offer:'취소 후 다른 지점에 재등록 요청',
 redirect:'수신 지점 재지정',replace:'취소와 재등록',claim:'수신한 실적 재등록'};
function actionResult(receipt){const k=receipt.kind;
 return k==='redirect'?'수신 지점을 변경했습니다. 이전 번호는 종료되었습니다. '+
  '새 인계번호 '+receipt.operation_id:
  k==='offer'?'재등록 대기입니다. 인계번호 '+receipt.operation_id:labels[k]+' 처리 완료.';}
const kindText=k=>({original:'등록',edit:'수정',cancel:'취소',replace:'교체 완료',
 offer:'인계로 취소',redirect:'수신 지점 재지정',claim:'재등록'}[k]||k);
function resetActionChoice(){pendingAction=null;$('action-confirm').hidden=true;
 $('action-interval').replaceChildren();}
function clearManaged(){resetActionChoice();selected=null;offer=null;historyOffset=0;
 $('new-trainer').replaceChildren();$('destination').replaceChildren();
 $('action-title').textContent='실적 처리';$('kind').replaceChildren();
 $('performance-detail').hidden=true;$('amend').hidden=true;
 $('handoff-code').hidden=true;$('handoff-id').value='';
 for(const id of ['selected-record','original-record','replacement-status',
  'linked-records','events'])
  $(id).replaceChildren();
 for(const id of ['new-description','new-amount','action-reason','new-day'])$(id).value='';}
function optionNames(select,entries){select.replaceChildren(new Option('선택하세요',''));
 for(const [id,name] of entries)select.add(new Option(name,id));}
function configure(){const k=$('kind').value;
 $('retarget').hidden=!['replace','claim'].includes(k);
 $('reroute').hidden=!['offer','redirect'].includes(k);
 $('value-fields').hidden=!['edit','replace','claim'].includes(k);$('reason-field').hidden=k==='claim';
 $('apply-action').textContent=labels[k]||'처리';
 $('action-title').textContent=offer?'수신 인계번호 '+offer.id:'실적 처리';
 const r=selected?.state.record,t=r?.trainer_id;
 optionNames($('new-trainer'),Array.from(trainers).filter(([,v])=>!offer||
  v.home_branch_id===offer.destination).map(([id,v])=>[id,v.name+' · '+id]));
 if(t&&k==='replace')$('new-trainer').value=t;
 else if(offer&&trainers.get($('trainer').value)?.home_branch_id===offer.destination)
  $('new-trainer').value=$('trainer').value;
 $('new-day').value=r?.occurred_on||$('day').max;$('new-day').max=$('day').max;
 $('new-description').value=r?.description||'';$('new-amount').value=r?.amount_won||'';
 $('action-reason').value='';
 const excluded=k==='redirect'?selected?.open_offer?.destination:trainers.get(t)?.home_branch_id;
 optionNames($('destination'),Array.from(branches).filter(([id])=>id!==excluded));
 resetActionChoice();}
function amendControls(locked){const k=$('kind').value;
 for(const item of $('amend').elements)item.disabled=locked;
 for(const section of ['retarget','reroute','value-fields','reason-field','action-confirm'])
  for(const x of $(section).querySelectorAll('input,select,button'))
   x.disabled=locked||$(section).hidden;
 for(const id of ['new-trainer','new-day','new-description','new-amount',
  'destination','action-reason',
  'action-interval'])$(id).required=!$(id).disabled;
 const t=offer?$('new-trainer').value:selected?.state.record.trainer_id;
 $('apply-action').disabled=locked||!k||!t||waiting.some(w=>w.trainer===t)||
  !$('amend').checkValidity()||(!$('reason-field').hidden&&!$('action-reason').value.trim())||
  (!$('value-fields').hidden&&!$('new-description').value.trim());
 for(const id of ['records','offers','linked-records'])
  for(const b of $(id).querySelectorAll('button'))
  b.disabled=locked;
 $('refresh-offers').disabled=locked;$('offers-prev').disabled=locked||offerOffset===0;
 $('offers-next').disabled=locked||!moreOffers;$('more-events').disabled=locked;}
function setKinds(kinds){$('kind').replaceChildren();
 for(const k of kinds)$('kind').add(new Option(labels[k],k));
 $('amend').hidden=!kinds.length;if(kinds.length)configure();}
async function offers(){const items=await json('/api/v1/admin/additional-performances/offers?'+
 new URLSearchParams({offset:offerOffset,limit:26}),{headers:{'X-Y3-Expected-Actor':owner.id}});
 await actor();$('offers').replaceChildren();moreOffers=items.length>25;
 for(const row of items.slice(0,25)){
  const li=document.createElement('li'),b=document.createElement('button');
  b.textContent=(branches.get(row.destination)||'수신 지점')+' · 대기 인계번호 '+row.id;
  b.dataset.offer=row.id;
  b.onclick=()=>action(async()=>{clearManaged();offer=row;setKinds(['claim']);});li.append(b);
  $('offers').append(li);}
 if(!items.length)$('offers').textContent='대기 중인 요청이 없습니다.';}
async function managed(t,id,append=false){
 if(!append)clearManaged();
 const d=await api('/'+t+'/management/'+id+'?'+
  new URLSearchParams({offset:append?historyOffset:0,limit:26}));
 await actor();
 if(!append){selected=d;$('performance-detail').hidden=false;
  $('selected-record').textContent=kindText(d.state.kind)+' · '+
   (trainers.get(t)?.name||'트레이너')+' · '+describe(d.state.record);
  $('handoff-code').hidden=!d.open_offer;$('handoff-id').value=d.open_offer?.id||'';
  $('original-record').textContent='최초 등록 · '+describe(d.original);
  $('replacement-status').textContent=({pending:'재등록 대기',replaced:'연결 재등록 완료',
   replacement:'정정으로 재등록된 실적'}[d.replacement_status]||'')+
   (d.open_offer?' · 수신 지점 '+branches.get(d.open_offer.destination):'');
  for(const link of d.linked){const b=document.createElement('button');
   b.textContent='연결 실적 '+link.record;
   b.onclick=()=>action(()=>managed(link.trainer,link.record));$('linked-records').append(b);}
  setKinds(['original','edit'].includes(d.state.kind)?['edit','cancel','replace','offer']:
   d.open_offer?['redirect']:[]);}
 for(const ev of d.events.slice(0,25)){const li=document.createElement('li');
  li.textContent=kindText(ev.kind)+' · '+ev.recorded_at.slice(0,19).replace('T',' ')+
   ' · '+ev.reason+' · 처리자 '+ev.actor+(ev.kind==='edit'?' · '+ev.before_description+' '+
   ev.before_won+'원 → '+ev.after_description+' '+ev.after_won+'원':'')+
   (ev.destination?' · '+(ev.prior_destination?branches.get(ev.prior_destination)+' → ':'')+
   branches.get(ev.destination):'');$('events').append(li);}
 historyOffset+=Math.min(25,d.events.length);$('more-events').hidden=d.events.length<=25;}
$('kind').onchange=()=>{configure();controls();};
for(const id of ['new-trainer','new-day','destination','new-description','new-amount',
 'action-reason'])
 $(id).oninput=()=>{resetActionChoice();controls();};
$('action-interval').onchange=controls;$('dismiss-action').onclick=()=>{clearManaged();controls();};
$('hold-action').onclick=()=>{resetActionChoice();
 $('message').textContent='처리를 보류했습니다.';controls();};
$('more-events').onclick=()=>{const r=selected.state.record;
 action(()=>managed(r.trainer_id,r.id,true));};
$('offers-prev').onclick=()=>{offerOffset=Math.max(0,offerOffset-25);action(offers);};
$('offers-next').onclick=()=>{offerOffset+=25;action(offers);};
$('refresh-offers').onclick=()=>{clearManaged();offerOffset=0;action(offers);};
$('amend').onsubmit=e=>{e.preventDefault();const k=$('kind').value,r=selected?.state.record;
 const t=k==='claim'?$('new-trainer').value:r.trainer_id,id=pendingAction||crypto.randomUUID();
 const cmd={kind:k,operation_id:id};
 if(k!=='claim'){cmd.source_id=r.id;cmd.reason=$('action-reason').value.trim();
  if(k!=='redirect')cmd.expected_version=selected.state.version;}
 if(['edit','claim','replace'].includes(k)){cmd.amount_won=$('new-amount').value;
  cmd.description=$('new-description').value.trim();}
 if(['claim','replace'].includes(k)){cmd.occurred_on=$('new-day').value;
  if(!$('action-confirm').hidden)cmd.choice=$('action-interval').value;}
 if(k==='replace')cmd.replacement_trainer=$('new-trainer').value;
 if(['redirect','offer'].includes(k))cmd.destination=$('destination').value;
 if(k==='claim')cmd.offer_id=offer.id;if(k==='redirect')cmd.offer_id=selected.open_offer.id;
 action(async()=>{pendingAction=id;waiting.push({trainer:t,op:id,action:true});persist();
  let outcome;try{outcome=await api('/'+t+'/actions',cmd);}
  catch(err){if([400,401,403,404,409,410,413,422].includes(err.status))forget(id);
   clearManaged();if(err.status===404)$('offers').replaceChildren();throw err;}
  await actor();forget(id);
  if(outcome.status==='home_choice_required'){options(outcome.options,'action-interval','action-confirm');return;}
  clearManaged();await records();await offers();
  $('message').textContent=actionResult(outcome.receipt);});};
async function syncTrainers(){const previous=$('trainer').value,items=new Map();
 let start=0;while(true){
 const page=await api('?offset='+start+'&limit=100');await actor();
 for(const t of page.items)items.set(t.id,t);
 start+=page.items.length;if(!page.items.length||start>=page.total)break;}
 trainers.clear();$('trainer').replaceChildren();
 for(const [id,t] of items){trainers.set(id,t);$('trainer').add(new Option(t.name+' · '+id,id));}
 if(items.has(previous))$('trainer').value=previous;
 else if(previous){clear();}}
controls();action(async()=>{await syncTrainers();
 const today=formatter.format(new Date());$('day').max=today;$('day').value=today;
 $('month').value=today.slice(0,7);waiting=JSON.parse(sessionStorage.getItem(key())||'[]');
 const dest=await json('/api/v1/admin/additional-performances/destinations',
  {headers:{'X-Y3-Expected-Actor':owner.id}});await actor();
 for(const b of dest)branches.set(b.id,b.name);await records();await offers();});"""
