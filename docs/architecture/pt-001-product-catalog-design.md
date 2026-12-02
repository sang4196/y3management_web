# PT-001 — Organization 공통 PT Product Catalog

Status: **LOCAL ACCEPTANCE PASS — IMPLEMENTED / INDEPENDENTLY VERIFIED** (2026-11-25).
Parent `538c7b7955e49a694da595d38d69c8940787b984`, branch `codex/pt-product-catalog`.
[CAT-1/CAT-2](../product/product-decisions.md#review-20261125-catalog-input-state), BR-PAY-001/005/011, PR-006을 따른다.
이 한정된 PT Operations Catalog의 책임·공개 계약만 기술 검토하며 전체 모듈 PROPOSED/다른 OPEN을 ACCEPTED로 바꾸지 않는다.
구현·한정 교정·재동결·새 독립 실행을 마쳤고 설계자가 로컬 인수했다. [결과](pt-001-product-catalog-results.md)와 [최소 근거](pt-001-product-catalog-review.json)를 따른다.

## 범위·소유권

현재 같은 Organization Master만 목록/직접 조회/생성/정보 수정/판매중단/자신의 작업 결과를 사용한다.
Branch Admin/Operator/Trainer 단독은 불가며 겸임은 독립 Master 권한으로 판단한다. 다른 Organization/이전 권한/클라이언트role·Scope를 믿지 않는다.
Branch별 중복 Catalog·가격은 도입하지 않는다. 일반 NonMaster Catalog 조회/발급 후보, 판매재개/삭제/Pass·PTSession/Payment/Settlement는 미구현 범위다.
판매중단은 새 Pass 발급만 차단한다는 기존 규칙을 유지하되 아직 Pass 발급 기능이 없으므로 실제 발급 차단을 구현했다고 주장하지 않는다.

`pt_operations`가 상품 current head/불변 버전 사실/operation receipt를 소유한다. Organization은 Branch, Workforce는 Trainer 보상을 계속 소유한다.
상품을 Organization private Repo에 넣거나 Workforce 내부를 읽지 않는다. Audit는 중요 변경의 typed 저장을 소유한다.
Application UoW만 모듈 private adapter를 조합한다. HTTP/use_cases는 공개 ports/DTO만 소비한다.
새 내부 HTTP/queue/service/프레임워크·dependency upgrade는 없다.

## 입력·상품 상태

생성/완성 정보 수정은 상품명·가격·총횟수·Payment Type·명시적 strict bool is_service를 입력한다.
is_service는 기존 서비스⇒FIXED 제약의 검증 가능한 사실이며 이름/가격0으로 추정하지 않는다. 모든 FIXED가 서비스라는 역정의도 하지 않는다.
is_service=true이면 FIXED_AMOUNT만 허용하며 false는 RATE/FIXED 둘 다 가능하다. 서비스 가격을0으로 강제하는 새 규칙은 만들지 않는다.
Product에는 Trainer Rate/Fixed 지급액/Base Salary를 저장하지 않는다.

이름은 비어있지 않은 trimmed 문자열/제어문자 금지/200문자 표현 한도다. UUID가 식별자이며 이름 유일성·이름으로 병합을 발명하지 않는다.
가격은 기존 금액과 같은 canonical0+정수 원 문자열(최대1024자리 표현), 소수/음수/null/누락·자동반올림/절사/지수·JS Number 변환은 금지한다.
횟수는 canonical positive decimal string으로 입력/응답하고 PostgreSQL bigint의1..9223372036854775807 표현 범위를 사용한다. JSON Number를 거치지 않아2^53 초과도 정확히 보존한다. bool/숫자형 JSON/소수/0/음수/누락·leading zero를 거부한다. 업무상 정수라는 의미와 wire string 표현을 구분한다.
표현상 한도를 새 업무상 가격/수량 상한으로 부르거나 AS-IS C# 타입 한도로 대체하지 않는다.
처음 selling=true다. 정보 수정은 판매 상태를 그대로 유지하며 selling 입력으로 중단 상품을 재개하지 못한다. 중단은 별도 명령이다.
일반 변경에 새 필수 사유/추가 Master 승인 절차를 도입하지 않는다. 생성/실제 수정/중단은 전후 버전·Actor/Role/시점 typed Audit를 남긴다.

## 불변 상품 버전·공개 계약

Product ID는 서버 UUID, version은 positive bigint다. 실제 정보 변경/판매중단만 version+1하며 각 버전의 이름/가격/횟수/방식/서비스/판매상태를 보존한다.
큰 이름/금액 전체를 거대한 UNIQUE/FK identity에 넣지 않는다. 최대200문자 Unicode와1024자리 가격의 전후값은 B-tree index 한계를 넘길 수 있다.
버전 identity(org,product_id,version)로 불변 사실을 참조하고 operation/Audit는 작은 typed identity/전후 version FK로 결속한다.
create의 before 없음은 null이며 가짜version0/가짜가격0으로 표시하지 않는다. edit/stop은 before 버전을 필수로 한다.
nullable-before FK가 create의 핵심 Actor/상품/after 결속까지 건너뛰지 않게 nonnull core와 optional-before proof를 분리한다.
같은Org/Actor Master·Branch Context null, kind/changed/version delta/source version과 audit/receipt identity를 CHECK/FK로 검증한다.
현재 head는 실제 불변 version을 참조하고 DB null/UNKNOWN/nonfinite numeric 우회를 막는다.

향후 Pass 발급은 검증된 현재 판매가능 상품의 버전/가격/총횟수/방식 사실을 공개 port로 소비해 발급 당시 조건을 보존해야 한다.
이번에는 실제 Pass/입력가격의 별도 할인·지급 계산을 만들지 않는다. 상품 변경으로 과거 버전이나 미래 Pass 원본을 mutable current row에 종속시키지 않는다.
역사 상품 사실을 current Catalog 설정으로 재계산하지 않는다. Source version은 이 설계의 감사/receipt/미래 발급 근거이지 새 청구/결제 기능이 아니다.

후보 API: GET/POST /api/v1/admin/products, GET/POST /api/v1/admin/products/{id},
POST /api/v1/admin/products/{id}/stop, GET /api/v1/admin/product-operations/{uuid}.
신규 경로는 UUID X-Y3-Expected-Actor를 현재 인증 Caller.account_id와 대조한다. 헤더는 권한 근거가 아니다. 쓰기는 CSRF를 요구한다.
create는 operation UUID+완성 입력, update는 operation UUID+expected_product_version+완성 입력, stop은 operation UUID+expected_product_version이다.
canonical fingerprint는 원래 Actor/Organization/상품/명령 전체에 결속한다. operation namespace와 receipt 조회는 org/원래 Actor·현재 Master로 제한한다.
일치 replay는 현재 인가·원래 기한 검증 후 원래 committed version과 current 상태를 구분한다. 다른 Actor/payload는 비노출/충돌이다.
새 stale version은 같은 값/이미중단이어도409다. valid same-values update/이미중단 stop은 receipt만 만들고 버전/Audit/활동 시각을 바꾸지 않는다.
create replay는 중복 상품을 만들지 않고 처음 기록한 상품/버전과 현재 상태를 반환한다.
목록은 created_at,id의 안정 순서와 offset/limit을 쓰며 한 요청 안 count/rows는 일관되게 읽는다. 페이지 간 snapshot 고정은 보장하지 않고 각 요청의 현재 결과다. 목록 갱신 시 선택/편집 snapshot을 섞지 않으며 쓰기는 별도 현재 detail/version CAS를 요구한다. 전체 Audit 열람/불필요 개인정보를 노출하지 않는다.

## 권한·잠금·화면

기존 installation→Actor accounts/AuthSessions→Product head UPDATE/공개 version 조회 순서로 검증한다.
현재 실제 global installation 직렬화를 우회한 가짜 경합을 만들지 않으며 실제 PID/잠금 대기와 CAS로 중복·충돌을 증명한다.
current head/불변 version/operation/typed Audit는 하나의 UoW다. Audit 실패/현재 Master 축소/원래 idle·absolute 만료면 전부 rollback한다.
authenticate(touch=False)와 원래 snapshot/final confirm_actor를 사용하고 실제 변경 성공만 touch한다. Repository별 commit은 금지다.
조회/receipt/replay/no-op도 최종 현재 Actor/Org/원래 기한을 확인하며 이전 권한으로 후속 데이터를 읽지 못한다.
버전 기록시각은 서버 기록시각이며 물리 PostgreSQL commit timestamp라고 하지 않는다.

기존 스타일의 Master 관리 화면 /products와 메뉴를 추가한다. 서비스 구분과 방식 제약·가격/횟수 명시 입력/판매중단 상태를 정확히 표시한다.
정보 수정으로 판매가 재개되지 않으며 판매재개/삭제 버튼을 넣지 않는다. UI는 인가의 대체가 아니다.
자신이 읽은 Product/version·Actor/generation을 고정하고 늦은 응답이 더 높은 알려진 version을 덮지 못하게 한다.
pending UUID/body/대상/Actor를 유지해 중복 제출을 막고 ACK 불명은 같은 UUID로 대사한다. 원래 결과를 현재로 재적용하지 않는다.
fresh 조회 게시 성공을 확인한 뒤 현재값을 표시하며, 원래 receipt 조회 시점과 fresh 시점을 섞지 않는다.
receipt404는 원 UUID/명령을 재시도하는 근거이며 그 자체로 최종 실패를 단정하지 않는다. 재시도의 효과 없음이 확정된 업무 거부(예:409/conflict)는 원 Actor를 다시 확인한 뒤 pending을 종료하고 낡은 편집 snapshot을 무효화한다. 현재 detail의 fresh 게시가 성공해야 새 CAS 편집을 허용한다. 네트워크/5xx·receipt 조회 인가 실패·actor_changed는 미확정 상태와 원 명령을 유지하며 모든4xx를 일괄 종료하지 않는다.
긴 가격/이름은 기존 반응형 wrapping/input 규칙을 유지한다. 원화는 문자열로 다룬다.

## 0022·의존성·검증

새0022만 추가하고 원래0001–0021/ADR/lockfile·공통 conftest/historical/legacy/WF3/WF4/WF5 helpers는 불변이다.
설치 관계 AEX 선취·정확21↔22 head·정책2/target14를 검증한다. 새 Catalog가 기존 업무 데이터를 소유한다고 재해석하거나 RF/Base 자료를 초기값으로 되돌리지 않는다.
empty Catalog만 lossless inverse 가능하며 head/version/operation(no-op 포함)/Audit 등 어떤 새 사실이 있어도 파괴 downgrade 전 거부한다.
실제 parent21에서 정상 RF/Base/Home/계정 사실을 만든 뒤22 전후 원래 전체 행을 보존하고 parent21/current22 서로 다른 head 거부를 검증한다.
새 Catalog-local helper는 실제22 inverse+stamp21 뒤 기존WF5 helper를 사용하며 요청 target 도달 시 즉시 멈춘다. 자료를 지워 하위 guard를 우회하지 않는다.
원래 target의 DDL 전 거부를 검사할 때는 같은 rollback-only Connection에서 실제 target shape를 준비·확인한 뒤 해당 guard만 관측한다. 준비 inverse DDL을 guard 실행으로 계산하거나 단언을 없애지 않으며, 마지막 rollback 뒤 원래22 전체 행/shape 보존도 검사한다.

pyproject.toml은 tool.importlinter만 한정 확장 가능하다. project/dependencies/dev/uv/build 내용·uv.lock은 바꾸지 않는다.
새 PT를 layer/공개계약/업무 모듈 private 접근 금지에 연결하고 기존 누락 Workforce Base private 경로도 forbidden 목록에 포함한다.
기존8개 계약은 약화하지 않으며 새 모듈 경계의 정적 검사를 추가한다. UseCase/router에 업무 규칙이나 private SQL을 몰지 않는다.

현재 Master/타Org/NonMaster/겸임·ExpectedActor/CSRF, 필수값/0원/1회/서비스FX/큰값·Unicode 최대값,
중복create/두CAS·no-op/replay·stop후update중단보존·이전version불변·Audit/원래Actor기한 rollback을 선정한다.
typed FK/NULL/큰 index key 회피, 실제21↔22/빈inverse/새사실 lossguard/하위 원래guard 보존을 실제PG로 검사한다.
기존 native fixture의 짧은 Catalog profile/별도manifest를 한정 확장하고 원래TLS/NSS/소유권/90초 cap/cleanup을 유지한다.
이전모드 회귀는 영향 기반으로 선정하며 Catalog mode를 기존모드 성적으로 대체하지 않는다. raw exact keyset/literaltrue/같은 run/binary를 기록한다.
개발→동결→새 독립 fast/의미 있는 선정PG/native→설계자 인수→전담 한글 상세 커밋/일반 feature push다.
Source/raw SHA·HEAD/index/ref/trust/hosts·실제 node/실패·미실행/경고와 자기 process/schema/auto 환경 정리를 대조한다.
원본 DB 적용/배포·새 lifecycle tool/framework/dependency·Pass/PT 지급/정산·다른 Product OPEN/전역 PROPOSED는 범위 밖이다.

## 2026-11-27 후속 증분 — 기본 PT 이용권 발급 (로컬 인수)

Parent `bfa1e1dec5c136ece20b8ed1e968db8715ac2de4`, branch `codex/pt-pass-issuance`.
[담당 A-1/B-1](../product/product-decisions.md#review-20261127-pass-issuance-trainer), BR-OPS-010/B3/B4/J3/B6/T1/T2를 적용한다.
현재 Master Organization/BA 관리 Branch/Operator 업무 Branch를 독립 union으로 검사하고 활성 Issued Branch에서 발급한다.
같은 조직 활성 Member는 Home 활성과 무관하며, 최초 담당은 실제 활성 Trainer만이다. Trainer Home/IAM 로그인 상태는 각각 독립이다.
선택용 Member의 이름/전체 전화/현재 Home 및 UUID/version, Trainer 최소 식별·Home/version, 판매 상품/허용 지점만 공개한다.
일반 Member/Trainer/상품 관리·보상/계정 권한을 확대하지 않고 기존 공개 port/상위 UoW를 조합해 Import Linter 경계를 유지한다.

Member 검색은 nonempty bounded POST JSON이며 query는 repr/error·URL/일반 로그에 노출하지 않는다.
`strpos` literal 부분 검색으로 %, _와 빈 정규화가 무조건 browse가 되지 않으며 동명/동일 번호·Home도 UUID로 명시 선택한다.
UI는 지점 선택지 로딩 중 검색을 막고 짧은/빈 후보 페이지에서 종료한다. Actor/Org/Scope/세션 nonce 세대와 늦은 응답 차단을 적용한다.

PT Operations가 발급 원본/원 Actor receipt를 소유한다. operation UUID+전체 명령/Actor·Org·선택 Branch/Member/Trainer/Product version을 묶고,
기존 설치행 FOR UPDATE→Branch 사실→Member UPDATE/Home 재검증→Trainer SHARE/Product UPDATE→typed Audit/최종 Actor proof를 사용한다.
최종 proof는 최초 세션 기한을 유지하며 성공 시각에 Pass/receipt/Audit를 함께 seal한다. 이 Audit 시각은 발급 완료 시각이다.
receipt/replay는 원 Actor+현재 Issued Branch 발급 Scope로 읽고 새 발급 적격성/최신 Member PII를 재공개하지 않으며 seal/touch에 도달하지 않는다.
상품 version의 정수 가격/총횟수/지급방식/서비스 snapshot을 FK로 정확히 묶는다. numeric key는 기존1024자리 상한 안이며 이름/PII를 넣지 않는다.
최초 잔여=상품 횟수·최초 담당·실제 발급 완료 시각은 원 발급 사실이다. receipt/UI는 최초 잔여를 표시하며 이후 조정/교체의 현재 값으로 해석하지 않는다.
할인/금액·횟수 입력/증빙·별도 시작일/만료일·후속 조정/만료/담당 교체/PT 진행/정산은 구현하지 않는다.

새0025만 추가하고 기존0001–24/행·정책2 target14를 보존한다. 정확25 runtime, 실제24↔25 rows/shape inverse와
발급/receipt/Audit가 있으면 손실 거부하는 guard를 검증했다. 개발자는 정적/로컬 검사, 독립 tester는 동결 뒤 PG/native를 수행했다.
기존 native runner의 selector/manifest만 확장하고 TLS/NSS/bwrap/90초 cap과 소유 환경 정리는 유지한다.
2026-11-28 이 기본 발급 증분을 설계자가 로컬 인수했다.
독립 PG는 실제24↔25 smoke1·1차 신규33·교정 native1·잔여32의 고유67개이며 fast279와 native4(16/22/9/14)를 통과했다.
최초 native 실패는 option의 visible 대기 결함으로 CJS1파일만 교정했고 실제 제품 byte는 불변이며 소유 실행 환경 정리를 완료했다.
기존 경고2건(Starlette httpx TestClient 사용·anyio BlockingPortal alias 폐기 예정)은 남아 있고 전체 PG 전수검사·원본 DB/운영 검증은 범위 밖이며 다른 Product OPEN·전역 PROPOSED/ADR은 유지한다.

## 2026-11-28 후속 증분 — 이용권 수동 만료/해제 (로컬 인수)

Parent `5d76593d0b2d8cc6fa116c754f277d26a83c8409`, branch `codex/pt-pass-expiration`.
승인된 BR-OPS-004를 적용하며 현재 Organization Master/Issued Branch BA만 처리한다.
BA(A)+Operator(B)는 A 발급 Pass만 관리하며 B의 발급 권한을 만료 목록/직접 ID/명령·receipt에 합치지 않는다.
현재 관할 Pass UUID/상품명/잔여/상태·version의 최소 목록/상세만 제공하고 발급용 Member PII 검색을 전용하지 않는다.
기존 Pass의 만료/해제는 Branch/Member/Trainer 비활성·상품 판매 중단 때문에 차단하지 않으며 신규 발급의 활성 조건과 구분한다.

PT Ops의 별도 상태 head/append version·명령 receipt·typed Audit를 새0026으로 추가한다.
최초 미만료 상태는 기존 Pass의 실제 issued_at에 묶고, 새 발급은 원래 seal 뒤 같은 UoW에서 초기화한다.
필수 사유는 trim nonempty 1..200 Unicode 문자/제어문자 금지이며 DTO repr·오류/로그에 노출하지 않는다.
현재 관리 Scope·원 Actor/전체 명령 UUID binding·현재 상태 CAS와 최초 인증 기한 최종 proof를 재사용한다.
실제 변경만 상태 버전/Audit/touch, stale no-op409, 같은 UUID replay는 원 committed/fresh current를 구분하고 재변경하지 않는다.
상태 순서는 Pass별 version과 nondecreasing 서버 최종 proof 시각/직전 상태 시각으로 보존한다.
Audit는 사유/전후·Actor/Issued Context와 같은 확정 시각에 결속하며 NULL↔UUID0 역할 별칭도 CHECK/FK로 차단한다.
발급 원본/원 receipt·최초 잔여·Member/담당 관계는 수정하지 않는다. 잔여의 현재 원천은 아직 변동 기능이 없는 발급 잔여다.
0026 inverse는 기본 미만료 상태만 손실 없이 제거할 수 있을 때 허용하고 상태 변화 또는 no-op receipt가 있으면 거부한다.

기존 UI/CSP·Actor 세대/nonce·늦은 응답 차단·ACK 대사를 재사용하고 UUID 형식만 직접 조회 URL로 보낸다.
수동 조정·담당 교체·지원 기능·실제/늦은 PT·정산과 다른 Product OPEN/전역 PROPOSED/ADR은 별도다.
개발자는 정적/로컬 smoke를, 독립 tester는 동결 뒤 실제25↔26/PG·native를 검증했다.
이 수동 만료/해제 증분을 설계자가 로컬 인수했다.
독립 PG는 실제25↔26 smoke1·최초2·교정1·잔여46의 고유50개이며 fast292/정적 검사와 native3(13/16/9)를 통과했다.
초기 synthetic Scope/login 검사 실패1은 실제 IAM PATCH를 사용하는 테스트1파일만 교정했고 제품 byte는 불변이다.
전체960 PG 중910개는 미선정이며 기존 경고2건(Starlette httpx TestClient 사용·anyio BlockingPortal alias 폐기 예정)은 남아 있고 원본 DB/운영 검증은 범위 밖이다.

## 2026-12-02 후속 증분 — 수동 잔여 횟수 조정 (로컬 인수)

Parent `6ff07ecd4e4af0891cb97abe9085a200aaf18aa3`, branch `codex/pt-pass-adjustment`.
[조정 A/B/C](../product/product-decisions.md#review-20261202-pass-adjustment)와 BR-OPS-009/B5/C12/C13를 적용한다.
현재 Issued Master/BA만, 비활성 발급 지점/사용 가능·소진·수동 만료 Pass도 처리한다. Operator Scope를 합치지 않는다.
자유 사유는 기존 private trim nonempty 1..200 문자 계약을 재사용한다. signed delta와 전후/Actor/시점·감사를 원자적으로 보존한다.
결과 음수는 부분 보정 없이 거부하고0은 허용한다. delta0은 최신 balance/state CAS 후 no-op receipt만 남기며 버전/Audit/touch를 만들지 않는다.

별도0027 잔여 head/append version을 두고 DB는 precision 미지정 정수 numeric, API는 canonical signed decimal 문자열,
UI는 BigInt를 사용한다. JSON number/bigint·Python int 문자열 제한이나 Decimal 기본 연산 정밀도로 수량을 잘라내지 않는다.
업무상 수량 상한을 추가하지 않으며 기존 공통8192byte 요청 자원 제한은 유지하고 DB 표현 한계의22003은422/전체 rollback으로 처리한다.
큰 수량을 B-tree에 넣지 않는다. [PG17 내장 SHA-256](https://www.postgresql.org/docs/17/functions-binarystring.html)의
`trunc(value)::text` commitment를 DB CHECK로 검사하고 작은 typed FK로 before/delta/after·사유/Actor/시점 이력을 결속한다.
NaN/Infinity/분수·음수 잔여와 nullable Actor alias는 별도 CHECK로 막는다.

원 발급 조건/최초 잔여·만료 플래그/상태 순서·Member/담당·과거 사실을 변경하지 않는다.
026 만료 version/operation/Audit에 당시 잔여/balance version을 backfill하고 이후 만료/no-op도 그 시점 snapshot에 결속한다.
만료/조정 committed receipt는 당시 값, 현재 상세/목록만 최신 잔여를 사용한다. UI 대사도 당시/현재 잔여를 구분한다.
기존 UoW의 설치행→상태 head→잔여 head 잠금·원 Actor/전체명령 UUID·두 현재 version CAS·최초 기한 proof를 재사용한다.
최종 proof 시각과 typed Audit를 함께 seal하고 현재 Issued 인가로 replay하며 원 명령/수량/시각을 재작성하지 않는다.

실제26 표본의 모든 원래 column/제약을 보존하고 기본 잔여만 손실 없이 제거 가능한 inverse를 검증한다.
조정 변화나 delta0 receipt가 있으면27→26을 거부한다. 상태 화면의 실제 조정 UI/API로 진입하며 부호 입력 가능한 text 키보드를 사용한다.
수동 조정 외 실제/늦은 PT·정산·담당 교체/새 상태·자동 만료 해제 및 다른 OPEN/전역 PROPOSED/ADR은 별도다.
개발자는 정적/로컬 smoke를, 독립 tester는 동결 뒤 실제 PG/native를 수행했다.
이 수동 횟수 조정 증분을 설계자가 로컬 인수했다.
독립 PG는 보존35·교정 actual25→head1·잔여19의 고유55개이며 대표2개 반복은 별도로 구분하고, fast314와 새 native17키 보존 결과·만료13/발급16키를 확인했다.
최초 fixture 기준선 실패1과 데이터가 있는 연속 migration 실패1을 보존했고,027 교정 후 실제25→27/26→27·구행 역변환은 통과했으며55006은 원 로그에서 직접 관측하지 않았다.
소유 실행 환경 정리를 완료했고 기존 경고2건·전체 PG 전수 미선정 및 원본 DB/운영 검증은 범위 밖이며 다른 Product OPEN/전역 PROPOSED/ADR은 유지한다.


## 기존 Pass 담당 교체 증분 (0028, 구현·검증 완료·로컬 인수)

BR-OPS-008/U1과 2026-12-02 A-1/B-1을 적용한다. 현재 Member Home의 Master/BA만 최소 Pass/현재 담당과
같은 조직의 업무상 활성 후보를 조회·교체한다. Issued Branch/Operator scope는 대체 근거가 아니며
비활성 Member/Home·잔여0·수동 만료 및 대상 Home 비활성/로그인 불가는 각 독립 사실로 유지한다.
Membership/Workforce 공개 최소 fact와 상위 UoW를 재사용하고 실제 Pass→Member·현재 Home/Trainer,
Member/assigned/대상 Trainer CAS·원 Actor/UUID 전체 명령·원 세션 기한을 최종 확인한다.
0028 별도 assigned head/append 이력·typed Audit를 원자 저장하며 최초 담당/발급 원본·잔여 ledger·만료를 보존한다.
동일 담당은 최신 CAS에서 receipt만 기록하고 version/Audit/touch는 늘리지 않는다. receipt는 원 Actor와
현재 Member Home 관리자만 대사하며 과거 committed 담당 ID에 현재 담당의 이름/Home을 붙이지 않는다.
Member 화면에 최소 Pass/담당/후보를 연결한다. ACK 불명은 동일 UUID만 재확인하며 Home 이동 후404는
옛 개인정보/선택을 비우고 UUID·불명을 유지한다. 명시 확인 후 현재 허용 회원 목록으로 복귀한다.
원27 행/shape와 25→최신 compound·default-only inverse/receipt 손실 guard를 검증 대상으로 삼는다.
과거 revision/공통 fixture·운영 DB·과거 PT/지원/Trainer 전체 회원 조회·정산은 이번 범위 밖이다.

로컬 인수 결과: 전체 PG1016개 중 선정65개 고유 노드가 통과했으며, 실제25→28/27→28의
기존 행·shape 보존과 lossless inverse·손실 guard를 확인했다.
fast323·Ruff·mypy178·Import Linter10이 통과했고, 담당 교체 native19와 최종 Member Home native14를
재확인했으며 이전 발급 native16의 통과 범위도 유지한다.
초기 native의 route.fulfill/unroute 경쟁과 이전 성공문구를 읽은 두 실패는 응답 완료 대기 및 새 저장의
문구 초기화·응답/현재 담당/상세 버전 확인으로 교정했고, 이후 실제 늦은 Home200 전달 회귀도
assignmentList의 상태 변경 전 generation·현재 선택 ID/version 확인으로 차단하여 통과했다.
기존 경고2개는 유지하며 PG951개 미선정 및 원본 DB 적용·운영 검증은 이번 인수 범위 밖이다.


## 개별 지원 지정·해제 증분 (0029, 구현·검증 완료·로컬 인수)

2026-12-02의 기존 답변 동일 적용을 따른다. 현재 Member Home Master/BA만 관리자 화면에서 최소 관계·
Trainer 후보 이름/UUID/version을 읽고 지정/해제하며 Trainer 일반 회원 조회/전화번호·PT/정산을 구현하지 않는다.
PT Operations의 조직/Member/Trainer pair unique head와 별도 append 순번/TZ-aware 시각 이력,
원 명령 UUID/Actor·현재 Member Home·전후 상태만의 typed Audit를 상위 UoW에서 원자적으로 저장한다.
Membership AssignmentMember.active와 Workforce의 기존 최소 공개 facts를 사용하고
설치 lock→현재 Branch→Member→Trainer→pair 순서, Member/pair/신규 Trainer CAS·최종 원 세션 기한을 확인한다.
신규/재지정만 양쪽 업무 활성이고 Home 운영/IAM 적격은 별개다. 해제는 비활성/중단/로그인 불가도 허용한다.
미존재 pair 읽기는 version0/false의 가상 현재값이며 해제404는 행/receipt/Audit를 만들지 않는다.
첫 실제 지정의 baseline0은 과거 허용 이벤트가 아니며 actual 변경만 순번/Audit/touch를 늘린다.
해제→재지정 전후 시점/순번은 보존하고 원 Actor receipt/replay도 현재 Member Home 관리 권한을 재확인한다.
현재 Member의 업무 비활성/Home 이동·Trainer 비활성/복귀/IAM 변화는 지원 관계를 자동 변경하지 않는다.
Member 패널은 현재 owner/CSRF와 generation/선택 ID·version을 묶고 늦은 성공·오류 모두 현재 선택에만 반영한다.
ACK 불명은 원 UUID로만 대사하며 Home 이동 후404는 옛 개인정보를 지우고 명시 확인 후 현재 목록으로 복귀한다.
실제28→29 보존/inverse·25→최신 compound·pair/receipt 손실 guard, 동시 최초 지정/CAS·최종 시각/rollback·
실제 지연 오류 및 UI를 검증 대상으로 한다. 과거 revision/공통 lifecycle·의존성/운영 DB는 변경하지 않는다.

로컬 인수 결과: 실제28↔29의 기존 행/shape·역변환/손실 guard와 seeded25→29가 통과했고,
선정 PG58개 고유 노드(초기52+구 guard 교정1+나머지5)가 통과했으며 native17 반복1회는 별개다.
fast331·Ruff·mypy184·Import Linter10과 최종 지원 native17·공유 Member Home native14·담당 교체 native19가 통과했다.
첫 helper 목표 revision 판정 실패는 해당 반환을 추가해 기존 guard를 유지하며 교정했고,
추가 native 제출 단계 미도달 이후 CJS의 실제 응답/request 대조·단계 진단으로 재실행해 통과했다.
해당 native 실패의 세부 원인은 관측 증거 이상으로 단정하지 않는다.
기존 경고2개는 유지하며 이번 결과는 선정 범위의 로컬 검증으로, 전체 PG·원본 DB 적용·운영 검증은 포함하지 않는다.
