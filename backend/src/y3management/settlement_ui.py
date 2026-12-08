"""Monthly payment review, explicit first close, and retrieval of its stored original."""

SETTLEMENT_PAGE = """<!doctype html><html lang="ko"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>월 정산 구성 조회</title>
<link rel="stylesheet" href="/members.css"><main id="settlement-review">
<a href="/account">내 계정</a>
<h1>월 정산 구성 조회</h1><form id="select-month"><label>트레이너
<select id="trainer" required></select></label><label>조회 월
<input id="month" type="month" required></label><button>조회</button></form>
<p id="message" role="status"></p><section id="report" hidden><h2 id="title"></h2>
<button id="open-closing" type="button">마감 검토</button>
<section id="closing" hidden><h3 id="closing-title"></h3><p id="closing-status" role="status"></p>
<p id="closing-amount"></p><ul id="closing-items"></ul>
<label id="accept-label" hidden><input id="accept-close" type="checkbox">
이 지급 내역과 비용 지점을 확인했습니다.</label>
<button id="confirm-close" type="button" hidden>월 정산 확정</button></section>
<p id="subtotal"></p><p id="total"></p><ul id="lines"></ul>
<section id="payments" hidden><h3>일반 PT 수당 계산 근거</h3><ul id="items"></ul>
<button id="previous">이전</button><button id="next">다음</button></section>
</section></main><script src="/settlement-components.js"></script></html>"""

SETTLEMENT_SCRIPT = r"""'use strict';
const $=id=>document.getElementById(id),base='/api/v1/admin/settlement-components/trainers';
let owner=null,busy=false,invalid=false,offset=0,snapshot=null,count=0;
const size=25;
let closingReview=null;
const closePath=()=>'/'+$('trainer').value+'/'+$('month').value+'/closing';
const storedKey=()=>'settlement-close:'+owner.scope;
function requests(){try{const data=JSON.parse(sessionStorage.getItem(storedKey())||'[]');
 return Array.isArray(data)?data:[];}catch{return [];}}
function pending(){return requests().find(forTarget);}
function remember(p){const entries=requests().filter(x=>!forTarget(x));
 if(p)entries.push(p);if(entries.length)sessionStorage.setItem(storedKey(),JSON.stringify(entries));
 else sessionStorage.removeItem(storedKey());}
function forTarget(p){return p&&p.t===$('trainer').value&&p.m===$('month').value;}
function clearClosing(){closingReview=null;$('closing').hidden=true;$('accept-close').checked=false;
 $('accept-label').hidden=true;$('confirm-close').hidden=true;
 for(const k of ['closing-title','closing-status','closing-amount','closing-items'])
  $(k).replaceChildren();}
async function json(url,options){const r=await fetch(url,options);
 const d=await r.json();if(!r.ok){const e=Error();e.status=r.status;e.detail=d.detail;throw e;}
 return d;}
async function actor(){const u=await json('/api/v1/auth/me');
 const role=u.roles.find(r=>r.role==='ADMIN'),scope=role&&
  JSON.stringify([u.account_id,u.organization_id,role.scope,role.branch_id]);
 if(!scope||(owner&&owner.scope!==scope)){const e=Error();e.status=403;throw e;}
 owner={id:u.account_id,scope};}
function api(path){return json(base+path,{headers:{'X-Y3-Expected-Actor':owner.id}});}
function controls(){const locked=busy||invalid||!owner;
 for(const e of $('select-month').elements)e.disabled=locked;
 $('open-closing').disabled=locked;$('accept-close').disabled=locked;
 $('confirm-close').disabled=locked||!closingReview||closingReview.status!=='ready'||
  !$('accept-close').checked;
 $('previous').disabled=locked||offset===0;$('next').disabled=locked||offset+size>=count;}
function clear(){clearClosing();offset=0;count=0;snapshot=null;
 $('report').hidden=true;$('payments').hidden=true;
 for(const key of ['title','subtotal','total','lines','items','message'])$(key).replaceChildren();}
function invalidate(){clear();invalid=true;owner=null;$('trainer').replaceChildren();
 $('message').textContent='현재 관리 권한을 다시 확인해 주세요.';}
async function trainers(){const selected=$('trainer').value,items=[];let start=0;
 while(true){const p=await api('?offset='+start+'&limit=100');items.push(...p.items);
  start+=p.items.length;if(!p.items.length||start>=p.total)break;}
 await actor();$('trainer').replaceChildren();
 for(const t of items)$('trainer').add(new Option(t.name+' · '+t.id,t.id));
 if(items.some(t=>t.id===selected))$('trainer').value=selected;}
async function run(fn){if(busy||invalid)return;busy=true;controls();
 try{await actor();await fn();}catch(e){clear();
  if(e.status===401||e.status===403||e.detail==='actor_changed')invalidate();
  else if(e.status===404){try{await trainers();}catch{invalidate();}
   if(!invalid)$('message').textContent='현재 조회할 수 있는 트레이너를 다시 선택하세요.';}
  else $('message').textContent=e.detail==='settlement_changed'?
   '자료가 변경되었습니다. 현재 월을 다시 조회하세요.':'조회하지 못했습니다. 다시 조회하세요.';}
 finally{busy=false;controls();}}
function won(x){if(x===null)return '미입력';const groups=[];
 for(let end=x.length;end>0;end-=3)groups.push(x.slice(Math.max(0,end-3),end));
 return groups.reverse().join(',')+'원';}
function add(id,msg){const li=document.createElement('li');li.textContent=msg;$(id).append(li);}
async function show(start=0){const t=$('trainer').value,m=$('month').value;
 if(!t||!m){clear();return;}const q=new URLSearchParams({offset:start,limit:size});
 if(start||snapshot&&offset)q.set('snapshot',snapshot);
 const r=await api('/'+t+'/'+m+'?'+q);await actor();clear();$('report').hidden=false;
 $('title').textContent=$('trainer').selectedOptions[0].textContent+' · '+m;
 $('open-closing').hidden=r.status==='finalized_snapshot_unavailable';
 $('open-closing').textContent=r.status==='finalized'?'확정본 보기':'마감 검토';
 if(r.status==='finalized'){$('message').textContent='월 정산이 확정되었습니다.';return;}
 if(!r.components){$('message').textContent=r.status==='finalized_snapshot_unavailable'?
  '정산이 확정된 월입니다. 당시 확정본이 없어 구성 금액을 표시할 수 없습니다.':
  '저장된 지급 근거를 확인할 수 없어 구성 금액을 표시할 수 없습니다.';return;}
 const c=r.components,a=c.additional;offset=start;count=c.ordinary_count;snapshot=r.snapshot;
 $('subtotal').textContent=c.known_subtotal_won===null?'확인된 지급 금액이 없습니다.':
  '확인된 금액 소계 · '+won(c.known_subtotal_won);
 $('total').textContent=c.calculated_total_won===null?'미확정 계산 합계 · 산출 전':
  '미확정 계산 합계 · '+won(c.calculated_total_won);
 add('lines','기본급 · '+won(c.base_won)+
  ({general:' (일반 일정)',manual:' (월별 지정)',missing:''}[c.base_source]||''));
 add('lines','일반 PT · '+c.ordinary_count+'건 · '+won(c.ordinary_won));
 add('lines','지원 수업 보상 · 입력 '+a.support_count+'건 · '+won(a.support_won)+
  ' · 미입력 '+c.pending_support_count+'건');
 add('lines','기타 추가실적 · '+a.other_count+'건 · '+won(a.other_won));
 if(c.base_input==='input_required')$('message').textContent='이 달의 기본급 입력이 필요합니다.';
 if(c.base_input==='released_without_activity')
  $('message').textContent='월별 기본급 지정이 해제되어 있습니다.';
 if(c.base_input==='no_evidence')$('message').textContent='이 달에는 지급 근거가 없습니다.';
 $('payments').hidden=!count;
 for(const row of r.ordinary_items){const b=row.basis;
  const detail=row.payment_type==='RATE'?
   '발급 당시 '+won(b.issued_price_won)+' ÷ '+b.issued_sessions+'회 × 수업 등록 당시 '+
    b.rate_percent+'% · 1,000원 단위 올림':'수업 등록 당시 고정액 '+won(b.fixed_won);
  const li=document.createElement('li'),d=document.createElement('details');
  const summary=document.createElement('summary'),basis=document.createElement('p');
  summary.textContent=row.slot_start.slice(0,16).replace('T',' ')+' · 수업 '+row.session_id+
   ' · 확정 수당 '+won(row.paid_won);
  basis.textContent=detail+' · 확정 수당 '+won(row.paid_won);
  d.append(summary,basis);li.append(d);$('items').append(li);}}
const closingReasons={month_not_ended:'한국 시간으로 아직 끝나지 않은 월입니다.',
 base_required:'기본급을 먼저 입력하세요.',
 no_payable_basis:'이 달의 적용 기본급 또는 지급 근거가 없습니다.',
 support_amount_required:'아직 금액이 입력되지 않은 지원 수업이 있습니다.',
 history_unconfirmed:'원본이나 역사 기록이 충분하지 않아 확정할 수 없습니다.',
 impact_unresolved:'수업 분류 또는 비용 지점의 소속 근거를 다시 확인하세요.',
 inactive_zero:'한 달 내내 비활성이고 지급할 금액과 실적이 없어 확정 의무에서 제외됩니다.'};
function drawClosing(r,note=''){clearClosing();closingReview=r;$('closing').hidden=false;
 // The closing review is a new full read. Drop the older paged preview entirely.
 offset=0;count=0;snapshot=null;$('payments').hidden=true;
 for(const k of ['message','subtotal','total','lines','items'])$(k).replaceChildren();
 const final=r.status==='finalized',f=r.facts;
 $('closing-title').textContent=final?'월 정산 확정본 · 1차':'월 정산 마감 검토';
 const reasons=r.reasons.map(code=>closingReasons[code]||'이 달의 지급 근거를 확인하세요.');
 $('closing-status').textContent=[note,...reasons,final?'확정 시각 '+
 r.confirmed_at.slice(0,19).replace('T',' ')+
 ' (한국 시간) · 처리자 '+r.actor_id+' · 확정 번호 '+r.operation_id:''].filter(Boolean).join(' ');
 if(final)$('open-closing').textContent='확정본 보기';
 if(f){$('closing-amount').textContent=(final?'확정 합계':'검토 합계')+' · '+won(f.total_won);
 for(const i of f.items){const category={base:'기본급',ordinary:'일반 PT',
 support:'지원 수업 보상',other:'기타 추가실적'}[i.kind];
 const when=i.slot_start?i.slot_start.slice(0,16).replace('T',' '):i.occurred_on||'';
 const source=i.kind==='base'?(i.source==='manual'?'월별 지정':'일반 일정'):i.description||'';
 const li=document.createElement('li');li.textContent=[category,when,source,won(i.amount_won),
 '비용 지점 '+i.cost_branch_name+' ('+i.cost_branch+')',
 '원본 '+i.id,'개정 '+i.revision].filter(Boolean).join(' · ');
 if(i.payment_type){const b=i.basis,d=document.createElement('details');
 const s=document.createElement('summary');
 s.textContent='수업 등록 당시 지급 근거';const v=document.createElement('p');
 v.textContent=i.payment_type==='RATE'?'발급 당시 '+won(b.issued_price_won)+' ÷ '+
  b.issued_sessions+'회 × '+
 b.rate_percent+'% · 1,000원 단위 올림':'수업 등록 당시 고정액 '+won(b.fixed_won);
 d.append(s,v);li.append(d);}$('closing-items').append(li);}}
 $('accept-label').hidden=r.status!=='ready';$('confirm-close').hidden=r.status!=='ready';
 if(final&&pending())remember(null);controls();}
async function inspectClosing(note=''){const r=await api(closePath());
 await actor();drawClosing(r,note);}
$('open-closing').onclick=()=>run(()=>inspectClosing());
$('accept-close').onchange=controls;
$('confirm-close').onclick=()=>run(async()=>{if(!closingReview||!$('accept-close').checked)return;
 const token=closingReview.review_token;let p=pending();
 if(!forTarget(p)||p.token!==token)p={t:$('trainer').value,m:$('month').value,
 id:crypto.randomUUID(),token};remember(p);
 const csrf=await json('/api/v1/auth/csrf',{headers:{'X-Y3-Client':'settlement-close'}});
 let r;
 try{r=await json(base+closePath(),{method:'POST',headers:{'X-Y3-Expected-Actor':owner.id,
 'Content-Type':'application/json','X-CSRF-Token':csrf.csrf_token},
 body:JSON.stringify({operation_id:p.id,review_token:p.token})});}
 catch(e){if(e.status===401||e.status===403||e.status===404)throw e;
  if(e.status===409){
   await inspectClosing('지급 구성이 변경되었습니다. 최신 내역을 다시 확인하세요.');
   return;}
  clearClosing();$('closing').hidden=false;$('closing-status').textContent=
   '처리 결과를 아직 확인하지 못했습니다. 마감 검토에서 다시 확인하세요.';return;}
 await actor();await show();drawClosing(r);});
$('select-month').onsubmit=e=>{e.preventDefault();clear();run(()=>show());};
for(const id of ['trainer','month'])$(id).onchange=()=>{clear();controls();};
$('previous').onclick=()=>run(()=>show(Math.max(0,offset-size)));
$('next').onclick=()=>run(()=>show(offset+size));
window.addEventListener('pagehide',()=>{clear();$('trainer').replaceChildren();});
window.addEventListener('pageshow',e=>{if(e.persisted)location.reload();});
controls();run(async()=>{await trainers();$('month').value=new Intl.DateTimeFormat('sv-SE',
 {timeZone:'Asia/Seoul',year:'numeric',month:'2-digit'}).format(new Date());
 const p=requests().reverse().find(x=>Array.from($('trainer').options).some(o=>o.value===x.t));
 if(p){
  $('trainer').value=p.t;$('month').value=p.m;await show();await inspectClosing();}
 else await show();});"""
