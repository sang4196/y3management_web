# 백엔드 개발·검증 안내

## QA 실행 자료와 정리

2026-10-14부터 WSL의 기존 pytest runner/fixture가 기본 임시 위치를 프로젝트 루트
`.local/qa/auto-<UUID>/`로 설정한다. 별도 QA 관리 CLI/서비스를 추가하지 않는다.
`run.json`에는 실행 식별자·시각·상태·경로의 device/inode/소유자, 프로세스의 PID와
시작 tick/boot ID, 알려진 포트·전용 테스트 schema를 기록한다. 비밀값은 기록하지 않는다.
일반 `tmp_path`와 HTTPS의 키·입력·로그·NSS/브라우저 프로필도 이 실행 폴더 안에 둔다.

자동 실행은 성공과 실패 모두 최소 결과 `latest-auto.json`을 먼저 기록하고, 자신이 만든
프로세스와 schema를 종료/제거한 뒤 실행 폴더를 정리한다. HTTPS는 허용된 boolean check와
브라우저 버전만 `latest-browser.json`에 유지한다. 원본 로그·캡처·전체 실행 환경을 계속
쌓지 않는다. PID 숫자만으로 종료하지 않고 생성 시 기록한 OS identity와 pidfd를 확인한다.
준비 실패에도 기존 fixture의 ExitStack이 자기 schema 정리를 시도한다. 살아 있는 프로세스,
미정리 schema, 소유권 불일치 또는 정리 오류가 있으면 폴더를 남기고 검사를 실패 처리한다.
강제 중단은 `run.json`의 owner identity로 발견할 수 있으며 자동으로 다른 환경을 지우지 않는다.

수동 검수에는 기존 CLI와 별도 가상 데이터/schema를 사용한다. `tests.conftest.qa_create("manual")`
로 검수 폴더를 만들고 기존 CLI의 환경 파일·인증서·실행 자료를 그 안에 둔다. Python에서
기존 CLI를 Popen으로 시작하면 `qa_register_process(process, run=run, port=port)`로 기록하고
`qa_stop_process(process)`로 동일한 프로세스만 종료한다. 직접 시작한 터미널 서버는 해당
터미널의 Ctrl-C로 종료한다. 검수 폴더는 종료만으로 삭제하지 않으며 원본 DB/설정·미디어를
옮기거나 공유 DB/볼륨을 초기화하지 않는다. 다음 코드는 기존 pytest 지원 함수를 이용한
상태 조회와 **검수 완료 후** 지정 폴더의 정리 예다. 새로운 관리 도구가 아니다.

```python
from pathlib import Path
from tests.conftest import qa_read, qa_finish, qa_cleanup

run = Path("<프로젝트 절대경로>/.local/qa/manual-<UUID>")
print(qa_read(run))  # 상태/OS identity; 인증정보 없음
qa_finish(run, "review-complete")  # 검수 완료·미사용 확인 후에만
plan = qa_cleanup(run)  # dry-run; held면 정리하지 않음
print(plan)
# 확인한 계획 그대로 지정 실행만 정리. 변경·실행 중·소유권 불일치는 거부한다.
if "plan" in plan:
    print(qa_cleanup(run, dry_run=False, expected_plan=plan["plan"]))
```

실패 환경 자체가 재현에 필요할 때만 `qa_finish(run, "retained", "비밀 없는 보존 사유")`로
파일 환경을 보류한다. 수동 DB의 보존/정리는 별도로 소유권을 검증해야 하며 파일 정리 함수가
DB/볼륨을 삭제하지 않는다. 자동 IAM fixture의 정상 종료는 자기 schema를 제거한다.
완료된 테스트의 오래된 링크나 당시 검수 대기 문구는 영구 보존 근거가 아니다.
legacy 경로는 새 표식을 붙여 검증을 우회하지 않고 내용·소유권·사용·공유 여부를 따로 확인한다.

예외: `/tmp/y3management-runtime`은 앱 전체의 고정 배타 잠금 경로다. 실행별로 옮기거나
잠금 파일을 삭제하면 중복 앱 방지가 깨지므로 유지한다. 명시적 pytest `--basetemp`와 복제한
synthetic conftest probe는 호출자 소유이며 상위 실행의 정리 책임 아래 둔다. 코드 복제가
필요하면 현재 dirty 파일까지 반영하되 `.local/qa`, `.git`, 가상환경·캐시를 재귀 복제하지 않는다.

현재 오프라인 corpus 입력 한 벌은 `.local/qa/corpus-inputs-3a5f62f0e18a/`에 있다.
`uv run --locked python tools/build_password_corpus.py ../.local/qa/corpus-inputs-3a5f62f0e18a --check`
로 기존 도구를 실행한다. 고정 source manifest의 7개 입력만 유지하며 중복 실험 환경은 필요 없다.
현재 운영 배포 구성은 없다. 향후 배포에는 `.local/qa/`·테스트 DB/키/프로필/원본 로그를
포함하지 않아야 한다. wheel은 기존 `src/y3management`만 패키징한다. 배포 도구는 추가하지 않는다.

## IAM-S2c 개발 증분 (2026-10-15)

`PATCH /api/v1/admin/accounts/{id}/login-id`는 같은 조직 Master가 ACTIVE Branch Admin의
`login_id`와 `expected_version`을 보내 변경한다. 현재 인증·CSRF를 검증하며 추가 암호 확인은 없다.
대소문자를 무시하고 원계정의 과거 예약 ID 복귀를 허용한다. 다른 계정은 예약 ID를 가져올 수 없다.
현재 ID만 로그인할 수 있다. 변경은 원래 암호/UUID/권한·Scope를 유지하고 대상 모든 세션을 철회한다.
현재 version의 정규화 동일 ID는 세션/version/감사까지 그대로 두는 no-op다.
실제 변경 성공은 현재 Master 세션의 활동 시각만 갱신하고 절대 만료와 다른 세션은 보존한다.
같은 트랜잭션의 최종 재인증에서 만료되면 변경 전체를 rollback한다.

계정의 고정 login budget key로 실패 횟수·cooldown·진행 중 예약을 유지한다. 익명 admission과
변경 후 계정이 엇갈리는 기술 경합은 503으로 종료하고 기존 lease를 보존한다. 새 admission부터
재시도하되 즉시 budget 반환을 보장하지 않는다. commit ACK 유실 때는 account UUID로 결과를 확인한다.
새 `0004_iam_login_id`는 key 또는 신규 감사가 남으면 downgrade를 거부한다.
[기술 설계](../docs/architecture/iam-004-login-id-design.md)와
[개발 검증 결과](../docs/architecture/iam-004-login-id-results.md)를 참고한다.

## IAM-S2b 개발 증분 (2026-10-15)

`POST /api/v1/auth/password`는 현재 인증된 본인의 `current_password`와 `new_password`만 받는다.
현재 암호 확인과 기존 새 암호 정책을 통과하면 자격/version 변경·전 AuthSession 철회·감사를
같은 트랜잭션으로 저장한다. 성공은 본문 없는 204이며 AUTH/PREAUTH cookie를 제거한다.
현재 장치도 새 암호로 다시 로그인해야 한다. 마지막 Master의 본인 변경도 허용한다.
실패하면 기존 자격/인증을 보존하고 로그인 실패 budget/cooldown은 변경하지 않는다.
ACK 유실 등 503이면 저장 결과가 불명확할 수 있으므로 새 로그인으로 확인하며 이전 자격을 보상 복구하지 않는다.
감사 action 추가는 새 `0003_iam_password` revision이고 기존 0001/0002는 유지한다.
현재 구현·검증 결과는 [S2b 결과](../docs/architecture/iam-003-password-change-results.md)를 따른다.
현재 실제 인수 대상은 Master/Branch Admin이다. Trainer 연결/운영 MFA·복구는 후속이다.

## IAM-S2a 개발 증분 (2026-10-14)

같은 Organization의 Master가 정상 차단된 Branch Admin을
`POST /api/v1/admin/accounts/{id}/restore`와 `expected_version`으로 복구한다.
기존 암호로 새 로그인해야 하며 옛 인증·credential·실패 횟수/cooldown은 부활하거나 초기화하지 않는다.
감사는 상태/version 변경과 같은 트랜잭션이고 새 명시적 migration은 `0002_iam_restore`다.
현재 [결과와 제한](../docs/architecture/iam-002-restore-results.md)을 따른다.
본인 암호 변경은 위 S2b 범위다. reset/추가 Master/ID 변경/운영 MFA·비상 복구는 아직 제공하지 않는다.

## IAM-S1 개발 실행 (2026-10-13)

IAM을 명시적으로 켜면 일회성 초기 Master 준비, 실제 암호 로그인, Branch Admin 발급/설정 링크,
조직·지점 범위 조회, 현재 로그아웃, 차단/관리 지점 변경과 전체 인증 철회를 제공한다.
S2a의 일반 Branch Admin 복구와 S2b 본인 암호 변경을 후속 제공하며
reset/추가 Master/Trainer 업무·운영 MFA는 제공하지 않는다. 운영 환경에서는 IAM 기동을 거부한다.
아래 Foundation/Windows 실행 기록은 해당 시점 이력이며 IAM 인수 결과와 구별한다.

1. WSL에서 `uv sync --locked`를 실행한다. 기존 고정 패키지 버전을 유지하고 해시 관련 5개만 추가했다.
2. 소유권이 확인된 `postgres-test` 또는 `postgres-dev`를 사용한다. 독립 검사에는 새 고유 schema를
   직접 준비한다. 기존 `public`/다른 schema·볼륨을 초기화하지 않는다. DB 소유권 검사는
   `tests/conftest.py`와 `y3management.ownership`에 있다.
3. 작업 소유의 0600 환경 파일에 아래 설정을 명시한다. 파일/비밀은 Git에 넣거나 출력하지 않는다.
4. `uv run --locked --env-file <환경파일> alembic upgrade head`로 명시적으로 migration한다.
   앱 기동은 schema를 생성하거나 migration하지 않는다.
5. 서버를 띄우기 전에 아래 Bootstrap 명령을 터미널에서 한 번 실행한다. 암호와 확인값은 숨김 입력한다.
   stdin pipe·기본 암호·force·reset은 지원하지 않는다. 이미 설치된 경우 비정상 종료한다.
6. 같은 origin의 신뢰 HTTPS 인증서/키로 서버를 실행한다. HTTP 예외·임의 forwarded 헤더 신뢰는 없다.

```bash
uv run --locked --env-file <환경파일> python -m y3management.cli bootstrap-initial-master \
  --organization <가상조직명> --login-id <최초ID> --confirm-database y3management_test
uv run --locked --env-file <환경파일> python -m y3management.cli serve \
  --cert <신뢰HTTPS인증서> --key <개인키> --port <포트>
```

필수 IAM 설정은 `Y3_IAM_ENABLED=true`, `Y3_ENVIRONMENT=test`(또는 development),
전용 대상의 `Y3_DATABASE_URL`, `Y3_DATABASE_SCHEMA`, 경로 없는 정확한
`Y3_CANONICAL_ORIGIN=https://localhost:<포트>`, CSPRNG 32바이트 이상에서 만든
`Y3_IAM_KEY`(최소 43문자), `Y3_SECURITY_STATE_CAPACITY`, `Y3_AUTH_SESSION_CAPACITY`다.
키는 실행 간 동일하게 보관하고 요청마다 재생성하지 않는다. 자원 상한은 계정 정책이 아니며
명시적 로컬 용량 설정이다. 자기소유 통합 검사에서는 상태 2048/인증 128을 사용한다.
용량 부족은 503이고 live 예산을 삭제하거나 무제한 fallback하지 않는다.
IAM을 켜지 않은 기존 health-only 구성은 유지한다. `/health/ready`는 DB 연결 검사이며 업무 인수 증거가 아니다.

S1 지원 실행은 단일 WSL 호스트/단일 ASGI worker다. 실제 앱 lifespan이 고정 경로
`/tmp/y3management-runtime/<DB·schema 식별자>.lock`을 획득하므로 같은 DB/schema의
다른 포트/별도 OS 프로세스도 동시에 기동할 수 없다. 실행별 lock 경로 override는 없다.
`Y3_WORKER_COUNT`는 1만 허용한다. 다중 컨테이너/호스트 배포의 자원 상한은 검증 범위 밖이다.
생성/검증/rehash는 공통 동시 2개 gate를 사용하며 무제한 큐를 만들지 않는다.

API 접두사는 `/api/v1`이다. `GET /auth/csrf`에는 `X-Y3-Client`와 정확한 Origin/Referer가 필요하다.
Origin/Referer가 없는 브라우저 same-origin GET은 Fetch Metadata와 custom header를 함께 검사한다.
변경 요청은 JSON과 정확한 Origin(없으면 엄격한 Referer), `X-CSRF-Token`을 요구한다.
인증은 HttpOnly/Secure/SameSite=Lax의 `__Host-y3-auth`, 준비는 `__Host-y3-preauth`를 사용한다.
유효 로그인 중 다시 로그인하면 현재 인증의 CSRF 확인 뒤 409이며 먼저 logout해야 한다.
목록의 허용 query는 offset/limit뿐이며 role/organization/branch를 입력해 범위를 넓힐 수 없다.

발급/재발급의 `setup_link`는 설정된 HTTPS origin의 `/activate#token=...`이고 한 번만 반환한다.
설정 페이지는 fragment를 메모리에 옮기고 URL에서 지운 뒤 POST로 소비한다. GET으로 활성화하지 않으며
설정 후 자동 로그인하지 않는다. 응답 유실 시 Master의 정확한 Login ID lookup으로 대상/version을
확인하고 PENDING_SETUP에 한해 새 링크를 발급한다. 원래 token 조회·맹목 재발급은 없다.
commit 결과 불명확은 503이며 이미 저장된 account/credential/session/audit를 보상 삭제하지 않는다.

암호 공급은 `src/y3management/iam/data`의 고정 manifest/라이선스가 있는 실제 목록에서
NFC 후 길이 15–128자 55,169개를 패키징했다. 저장 artifact는 원문 대신 정렬된 UTF-8 SHA-256
지문 목록 `blocked-sha256.txt`이며 입력을 NFC 처리한 뒤 같은 지문으로 전체 일치를 검사한다.
공개 사전의 토큰 형태 원문을 배포하지 않으면서 같은 항목을 모두 차단한다. 이는 차단 사전의
표현 방식이며 실제 계정 암호 저장은 기존 Argon2를 유지한다. 짧은 반복 seed 4개도 유지한다.
앱은 전체 artifact manifest와 각 파일 checksum을 확인하고 오류 시 기동을 거부한다.
`python tools/build_password_corpus.py <고정 원문 디렉터리> --check`로 원문에서 동등성을 재현한다.
원문 URL/checksum은 source-manifest.json에 있고 요청 중 네트워크 조회/빈 목록 fallback은 없다.
갱신은 새 고정 공급의 분포/유한 약암호·정상문구 회귀와 라이선스를 검토한 후 artifact manifest 및
코드에 고정한 manifest checksum을 함께 변경하는 별도 검토 작업이다. 한국어 유출 대표성/모든 변형 탐지는
보장하지 않으며 일반 단어 부분 포함·hash 입력 trim/casefold는 적용하지 않는다.

```bash
bash check.sh fast
bash check.sh db
# IAM 실제 PG/CLI/API 검사만 (새 자기소유 schema 생성/제거)
uv run --locked --env-file .env.example pytest tests/test_iam.py -m postgres --require-postgres
# 실제 신뢰 HTTPS 브라우저 (추가 의존/리소스는 아래 참조)
uv run --locked --env-file .env.example pytest tests/test_iam_browser.py -m postgres --require-postgres -s
```

브라우저 검사는 WSL의 openssl/bubblewrap/apt/dpkg-deb와 기존
`/home/shlee/.cache/ms-playwright/chromium-1234/chrome-linux64`,
`/home/shlee/Workspace/ai/01.codex/sj_company/node_modules/playwright-core`(1.62.1),
`/home/shlee/.local/share/node/node-v22.23.2-linux-x64/bin/node`를 요구한다.
libnss3-tools는 자기 임시 디렉터리에 다운로드/추출하고 CA 신뢰는 namespace에만 적용한다.
인증서 검증을 끄지 않는다. 미설정/도구 부재를 skip/통과로 바꾸지 않는다.
별도 임시 TLS/프로필/서버와 무작위 schema만 사용하며 종료 시 서버·브라우저·DB schema를 정리한다.
현재 `.local/qa/latest-browser.json`에 비밀 없는 최신 결과만 유지하고 실행의 input/키/프로필/원본 로그는 종료 때 정리한다.
Docker 서비스/기존 schema는 삭제하지 않는다. 지원 브라우저 전체/실운영 성능·배포 검증이 아니다.

## WSL Ubuntu 개발 환경 (2026-09-18 WSL로 이전)

현재 작업 위치는 `/home/shlee/Workspace/ai/01.codex/y3management_web/backend`다. 아래 Windows 절과 FOUNDATION-002의 BLOCKED 기록은 이전 환경의 이력이다. WSL에서는 Python 3.13.15와 uv로 가상환경을 재구성했다.

```bash
uv sync --locked
bash check.sh fast
docker --context wsl-ubuntu compose up -d postgres-dev postgres-test
bash check.sh db
uv run --locked --env-file .env.example uvicorn y3management.main:create_app --factory --host 127.0.0.1 --port 8000 --reload --reload-dir src --no-access-log --log-config logging.json
```

`wsl-ubuntu`는 Ubuntu 내부 Docker Engine 29.8.1의 `unix:///run/docker-wsl.sock`에 연결한다. Docker Desktop의 기본 소켓과 분리했으며 데이터는 D 드라이브의 Ubuntu 가상 디스크에 저장된다. WSL용 Compose/Buildx를 우선 사용한다. 통합 fixture는 Windows에서는 기존 desktop-linux 엔드포인트, Linux에서는 이 명시적 WSL 엔드포인트만 허용하며 기존 Compose 소유권·포트·DB/role 검증을 유지한다. 다른 Linux 환경이 자동 지원된다고 가정하지 않는다.

`check.sh`는 `check.ps1`과 같은 빠른 검사 및 필수 DB 검사 진입점이다. 제품 코드·업무 스키마·의존성 버전은 변경하지 않았다.


현재 WSL 환경에서는 빠른 검사와 실제 PostgreSQL 기반 검사 3개가 통과했다. 실제 연결·commit/rollback·세션 정리·health 및 Alembic 온라인 `current`를 확인했으며, [WSL 이전 검증 기록](../docs/architecture/wsl-migration.md)을 따른다. 필수 DB 검사의 설정 누락·skip/xfail·미수집은 성공으로 처리하지 않는다. [FOUNDATION-002의 Docker BLOCKED 기록](../docs/architecture/foundation-002.md)과 FOUNDATION-001 결과는 당시 Windows 환경의 이력으로 유지한다. 업무 schema migration·지급 계산 및 업무 동시성·운영 배포 준비 검증은 완료하지 않았다.

이 결과는 WSL로 이전한 Foundation 시점의 기록이다. 당시 검증 범위는 [Foundation-001](../docs/architecture/foundation-001.md)과 [ADR-0003](../docs/decisions/0003-foundation-tooling.md)에 있다. 현재 Trainer의 로그인 후 PT 진행 등록 경로와 검증 범위는 [첫 PT 진행 기록](../docs/architecture/data-and-transactions.md#pt-first-registration)에 있다.

## Windows PowerShell 설치

저장소 루트에서 시작한다. uv가 PATH에 있으면 아래 bootstrap 대신 해당 uv를 사용할 수 있다. 이 작업은 uv 0.12.15로 검증했다. bootstrap은 전역 패키지를 변경하지 않고 ignored .tools에 설치한다.

```powershell
python -m pip install --target .tools/uv uv==0.12.15
$uv = (Resolve-Path .tools/uv/bin/uv.exe).Path
Set-Location backend
& $uv python install 3.13.15
& $uv sync --locked
# 기존 .env가 있으면 덮어쓰지 않는다.
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

이후 명령의 작업 위치는 backend/다. 새 PowerShell에서 시작하면 저장소 루트에서 $uv를 다시 지정한다. uv.lock은 커밋 대상이며 .venv/.env/.tools/cache는 제외한다. 예시 비밀번호는 로컬 전용이고 운영에는 허용하지 않는다.

## 전용 로컬 PostgreSQL

먼저 `docker context inspect desktop-linux --format '{{.Endpoints.docker.Host}}'`가 로컬 `npipe:////./pipe/dockerDesktopLinuxEngine`인지 확인한다. 원격 대상이면 진행하지 않는다. 현재 context를 전역 변경하지 않고 명시적으로 지정한다. FOUNDATION-002에서 아래 start는 시간 초과, 이후 status는 stopped였다. config 구문은 검증했지만 서비스 기동은 미수행이다.

```powershell
docker desktop start --timeout 60
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
docker --context desktop-linux version
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
docker --context desktop-linux compose config --quiet
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
docker --context desktop-linux compose up -d postgres-dev postgres-test
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
docker --context desktop-linux compose ps
```

전용 프로젝트 y3management-foundation 아래 개발 DB/role y3management_dev(127.0.0.1:55432)와 테스트 DB/role y3management_test(127.0.0.1:55433), 별도 볼륨을 사용한다. 다른 프로젝트/C# DB를 재사용하지 않는다. 기존 컨테이너/볼륨 자동 삭제·reset 명령은 제공하지 않는다. 초기 환경변수는 이미 초기화된 볼륨을 덮어쓰지 않으므로 연결 실패 시 대상을 확인하고 데이터를 자동 삭제하지 않는다.

## 개발 실행

```powershell
& $uv run --locked --env-file .env uvicorn y3management.main:create_app --factory --host 127.0.0.1 --port 8000 --reload --reload-dir src --no-access-log --log-config logging.json
```

별도 터미널:
```powershell
Invoke-RestMethod http://127.0.0.1:8000/health/live
Invoke-WebRequest http://127.0.0.1:8000/health/ready
```

live는 DB와 무관하게 200이다. ready는 SELECT 1 연결 확인 성공 시 200, 실패/응답 대기시간 초과 시 503이며 상세 DB 오류를 반환하지 않는다. 성공은 미래 업무 테이블·migration·권한·급여 계산 검증을 뜻하지 않는다. 설정 파일은 자동 로딩되지 않으며 --env-file은 명시적 개발 선택이다.

## 설정

| 환경변수 | 조건/기본값 |
| --- | --- |
| Y3_ENVIRONMENT | 필수: development / test / production |
| Y3_DATABASE_URL | 필수: 단일 postgresql+psycopg URL, 명시적 role/password/host/port/database. 출력 금지 |
| Y3_LOG_LEVEL | DEBUG/INFO/WARNING/ERROR/CRITICAL, INFO 기본. 앱 로그 수준 |
| Y3_DB_CONNECT_TIMEOUT_SECONDS | 2–30초, 3 기본 |
| Y3_DB_POOL_TIMEOUT_SECONDS | 0초 초과–30초, 2 기본 |
| Y3_DB_STATEMENT_TIMEOUT_MS | 100–30000ms, 2000 기본 |
| Y3_READINESS_TIMEOUT_SECONDS | 0초 초과–30초, 4 기본 |
| Y3_TEST_DATABASE_URL | 실제 DB 테스트의 별도 opt-in; 앱 URL을 대신 쓰지 않음 |

개발/테스트는 loopback과 지정 DB/role만 허용한다. 운영에는 개발/테스트 DB/role 및 예시 비밀번호를 거부하며 fallback이 없다. 현재 DB URL query는 sslmode/sslrootcert만 허용해 host/service/timeout 우회 설정을 차단한다. 운영 TLS·인증 방식은 배포 설계에서 결정한다.

기본 로그는 시작/종료/일반 오류 코드만 기록한다. 요청 URL·본문·인증 헤더·예외 traceback·DB URL을 기록하지 않는다. SQL echo/접근 로그도 끈다. 향후 민감정보 없는 관측 체계와 진단 코드는 별도 설계한다.

## 실행 가능한 검사

빠른 검사는 .env를 불러오지 않으며 PostgreSQL 성공 경로 3개를 명시적으로 제외한다. 제어된 로컬 연결 거부의 실제 드라이버 검사는 포함한다. 다음 wrapper는 하위 검사 실패 즉시 non-zero로 종료한다. ExecutionPolicy Bypass는 해당 PowerShell 프로세스에만 적용하며 전역 설정을 변경하지 않는다.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\check.ps1 -Mode fast
```

실제 DB 필수 검사는 전용 테스트 서비스 준비 후 실행한다(아래는 Windows 명령이며, 당시에는 preflight 실패/non-zero까지 확인했다. 현재 WSL에서는 위의 `bash check.sh db`로 통과했다):
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\check.ps1 -Mode db -EnvFile .env.example
# 같은 pytest 직접 명령; 개인 로컬 설정은 .env.example 대신 .env 사용 가능
& $uv run --locked --env-file .env.example pytest -m postgres --require-postgres
```

Y3_TEST_DATABASE_URL 누락은 exit 4이며 개발 URL fallback은 없다. --require-postgres에서 선택된 postgres 테스트가 없으면 exit 4다. DB 테스트 skip/xfail/XPASS 또는 call 통과 누락도 non-zero다. 연결/preflight 실패는 exit 1이다. 일반 전체 pytest도 선택된 DB 테스트에 설정이 없으면 실패한다. DB 없는 검사에는 `-m "not postgres"`를 명시한다. wrapper의 EnvFile 생략 시 외부 환경변수만 사용한다.

쓰기 검사 전에 Settings 검증에 더해 `127.0.0.1:55433`, query override 없음, Docker 로컬 endpoint, Compose 프로젝트/서비스 label 및 포트 소유권을 확인한다. 이어 실제 DB/role `y3management_test` 및 서버 포트 5432를 확인한다. 비밀번호/DSN 대신 검증된 host/port/database/service만 출력한다. 통합 검사 대상은 Windows의 `desktop-linux` 또는 위 WSL의 `wsl-ubuntu`에 있는 이 전용 Compose 구성이다. 그 밖의 환경이나 native DB를 검증하려면 명시적인 대상 소유권 검증을 먼저 마련해야 한다.

통합 검사는 테스트 전용 `foundation002_<UUID>` 테이블 하나를 만들어 앱의 Engine/Session에서 commit 및 예외 rollback 후 다른 Session으로 결과를 확인한다. finally에서 자신이 만든 테이블만 삭제하며 schema/database reset은 없다. 앱 metadata나 Alembic revision에는 넣지 않는다. 정상 종료 후 별도 데이터 정리는 불필요하다. 강제 중단으로 객체가 남으면 실행 소유자가 해당 UUID 객체를 확인한 후 그 객체만 정리한다. 광범위한 drop/reset이나 볼륨 삭제를 실행하지 않는다. 다른 프로젝트 서비스는 중단하지 않는다.

## Alembic

```powershell
& $uv run --locked alembic heads
& $uv run --locked --env-file .env alembic upgrade head --sql
# 실제 전용 테스트 DB 준비 후: 대상 검증을 거쳐 온라인 current 실행
& $uv run --locked --env-file .env.example pytest -m postgres --require-postgres -k alembic
```

heads는 현재 revision 없음, offline upgrade는 환경 로딩/SQL 생성 경로 확인뿐이다. 현재 출력은 BEGIN/COMMIT이며 업무 schema 검증이 아니다. target_metadata와 revision이 없고 가짜 initial migration을 만들지 않았다. 앱은 create_all/자동 migration을 실행하지 않는다.

온라인 테스트는 preflight와 실제 연결 확인 후 자식 프로세스에 Y3_ENVIRONMENT=test, 검증한 Y3_TEST_DATABASE_URL을 Y3_DATABASE_URL로 주입해 `python -m alembic current`를 실행한다. 앱과 같은 load_settings/Database 경로를 사용한다. Windows 당시에는 preflight에서 차단됐지만 현재 WSL에서는 온라인 `current`가 통과했다. 첫 업무 revision의 upgrade/downgrade 검증은 별도 작업이다.

향후 schema 승인 뒤 별도 명령으로 migration을 작성·리뷰·적용한다. 운영에서는 앱 시작과 migration 실행 주체/순서를 분리해야 한다.

## 운영 형태의 실행 — 배포 미검증

서버용 환경변수는 외부에서 미리 주입한다. 개발 .env를 로딩하지 않는다. PowerShell 예시(backend/):
```powershell
& $uv sync --locked --no-dev
& $uv run --locked --no-dev uvicorn y3management.main:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log --log-config logging.json
```

Linux 서버 문서 예시(backend/, uv 설치 및 외부 설정 주입 후):
```sh
uv sync --locked --no-dev
uv run --locked --no-dev uvicorn y3management.main:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log --log-config logging.json
```

reload가 없고 loopback만 바인딩한다. 실제 서버/프로세스 관리자/프록시 구성은 미정이며 운영 Linux 서버 배포와 production DB 연결은 검증하지 않았다. Windows 로컬에서는 동일 factory의 비-reload liveness만 확인했다. --no-dev sync 이후 개발 검사는 uv sync --locked로 dev 그룹을 복구한다. migration은 별도 명령이며 배포 시 자동 실행하지 않는다.

WSL 이전 후 실제 검증 결과는 [WSL migration](../docs/architecture/wsl-migration.md)을 따른다.

## IAM-014 비밀번호 전용 개발 실행

현재 v1의 Master·Branch Admin·Operator·Trainer 및 혼합 역할은 ID/비밀번호로 로그인한다.
IAM을 켤 때 `Y3_IAM_MODE=password`를 명시한다. 과거 `s1_password`/`mfa` 모드는
거부하며 설정 누락에 따른 fallback은 없다. production 거부는 유지한다.
정책은 [IAM-014](../docs/architecture/iam-014-password-only-design.md), 전환·보존 계약은
[상세 계약](../docs/architecture/iam-014-password-only-transition.md)을 따른다.

새 전용 빈 DB에는 기존 명시 migration 절차로 `0018_withdrawn_operator_move`까지 적용한다.
현재 runtime은 정확한 0018과 기존 0014 대상 policy 2 전이를 함께 확인한다.
0016은 Operator 신규 발급 도입 당시의 역사적 revision이며 현재 runtime의 실행 대상이 아니다.
기존 DB 전환은 별도 승인·유지보수 작업이다. 구 앱·CLI·GC를 중지하고 원본 backup과
대상을 확인한 뒤 같은 ProcessGuard를 획득한다. 자동 원본 DB 전환이나 프로세스 종료는 없다.
앱/CLI와 각 UoW는 revision·설치 정책 marker 일치를 검사하며 구 source/session은 소비하지 않는다.
전환 실패는 전부 rollback한다. COMMIT 불명은 전환 ID·marker·typed 이력을 읽어 대사하며
버전 증가 UPDATE를 반복하지 않는다. 기존 13 revision과 durable 감사·키·사건 기록을 보존한다.
데이터가 있는 0014의 downgrade는 DDL 전에 거부한다. 모든 업무/auth/audit 표가 비고
전환 집계도 전부 0인 전역 빈 상태만 0013 왕복을 허용한다. 행을 지워 조건을 만들지 않는다.

Master와 현재 관리 지점의 Branch Admin은 `/operator-accounts`에서 Operator를 발급한다.
수신자는 최초 설정 링크에서 비밀번호를 정한 뒤 `/login`으로 로그인한다. 응답 유실 시
정확한 ID로 상태를 확인하고 미설정 계정만 명시적으로 재발급한다. 개발 검사는
`tests/test_operator_onboarding.py`와 기존 HTTPS `tests/test_iam_trainer_browser.py`를 사용한다.

기존 계정의 Operator 부여·회수·같은 지점 재부여는 `/operator-roles`의 정확한 ID 조회로
관리한다. Master는 같은 조직 범위, Branch Admin은 현재/보존 Operator 업무 지점 범위만
관리하며, 단일 업무 지점 이동은 Master만 활성 목적지로 수행한다. 관리자 관리 지점과
Trainer Home은 이동하지 않는다. 회수된 Operator도 보존 grant가 있으면 모든 계정 상태에서
이동할 수 있으며 회수·차단·reset 대기를 그대로 유지한다. 비활성 출발지는 허용하고 새 목적지는
활성 지점이어야 한다. 재부여와 필요한 링크 재발급은 새 현재 지점에서 별도로 수행한다.
이 화면은 제한된 관리 UI이며 일반 계정 목록을 제공하지 않는다.
순수 Operator 회수 후 역할0인 계정은 로그인할 수 없지만 계정·암호·grant 이력은 보존하며
기존 Master 수명/재설정 관리 대상에 남는다. 본인 역할·지점의 실제 변경은 기존 세션을
폐기하므로 다시 로그인한다. 응답 유실은 자동 재전송하지 않고 같은 Actor로 재인증한 뒤
`마지막 요청 확인`으로 대사하며, 과거 확정 결과와 현재 상태를 구분한다.

Operator 초기 설정 재발급은 `expected_version`(계정)과 `expected_operator_version`을
모두 요구한다. `/operator-accounts`와 Master의 `/account-lifecycle` 초기 설정 동작은
현재 계정 version·업무 Branch·Operator version을 확인하며 과거 링크를 복원하지 않는다.
새 Operator 역할 조회·변경·이동·영수증 API만 UUID 헤더 `X-Y3-Expected-Actor`를 요구한다.
이 헤더는 해당 API만의 문맥 전제이며 인증된 현재 Actor와 다르면 처리 전 409다.
권한은 계속 실제 Caller로 검사한다. 화면은
조회·쓰기·대사 전후 로그인 Actor를 재대조하고 계정이 바뀌면 선택·pending 사용을 중단한다.
기본 명령 계약은 [IAM-017](../docs/architecture/iam-017-operator-management-design.md),
회수 상태 이동은 [IAM-018](../docs/architecture/iam-018-withdrawn-operator-move-design.md)을 따른다.
새 0018은 이동 감사의 전후 granted 동일 조건만 확장한다. 회수 이동 감사 또는
`action=move/granted=false` receipt(같은 지점 no-op 포함)가 있으면 17로 downgrade할 수 없다.
일반 회수 grant/회수 이력만으로는 이 downgrade를 막지 않는다. 이력을 삭제해 내려가지 않는다.
원래 0001–0017은 유지하며 원래17 runtime과 현재18 runtime은 서로의 revision을 거부한다.
이 안내 갱신 자체는 추가 실행 검증을 뜻하지 않는다.

최초 Master는 `bootstrap-initial-master`의 보호된 TTY에서 비밀번호를 입력해 준비한다.
`--enrollment-file`은 제거됐다. `/login`에서 비밀번호로 로그인하며 추가 Master/Branch Admin은
발급받은 `/activate#token=...`에서 직접 비밀번호를 설정한다. 설정 완료는 자동 로그인이 아니다.
`/enroll`, `/passkeys`, `/recover`와 WebAuthn options/verify API는 제공하지 않는다.
설치 exit 2의 `INSTALLATION_COMMIT_UNKNOWN_VERIFY_EXISTING_INSTALLATION`은 설치 상태 대사가
필요하다는 뜻이다. bootstrap을 맹목 재실행하거나 SQL로 자격을 복구하지 않는다.

실행 자료는 기존 pytest의 고유 `.local/qa/` 폴더·소유 schema·process 정리 절차를 사용한다.
WSL 빠른 검사는 `bash check.sh fast`, 별도 전용 Compose DB 검사는 `bash check.sh db`다.
전환 대상 검사는 `tests/test_password_transition*.py`, 인증/복구 대상은 `tests/test_iam*.py`다.
역사적 migration 검사는 당시 revision에서 준비하며 새 0014 전역 빈 조건과 구별한다.
원래 실행 경로를 검증하는 일부 테스트는 고정 Git revision의 backend를 소유 임시 폴더에
추출하고 그 `uv.lock`으로 별도 환경을 만든다. 과거 WebAuthn은 그 역사적 테스트 환경에만
존재하며 현재 runtime 의존성이 아니다. 보관된 소스의 DB 소유권 검사 코드가 현재 코드와
동일한지 먼저 비교하고, 해당 모듈의 위치 정보만 실제 저장소 Compose 경로로 연결한다.
소유권 검사를 건너뛰거나 Compose/DB를 변경하지 않는다. 이 임시 경로 조정은 과거 배포 재현과
구별한다. 실행하지 않은 전체 회귀/HTTPS 검증을 통과로 보지 않는다.

과거 MFA-A/MFA 관리 계약과 성적은 [IAM-005](../docs/architecture/iam-005-mfa-a-design.md),
[IAM-006 결과](../docs/architecture/iam-006-mfa-management-results.md)에 이력으로 남는다.
현재 실행 방법은 이 절과 IAM-014를 따른다.

### 관리자 비밀번호 재설정 (IAM-007, 결합 후보 인수 대기)

현재 정상 Master는 같은 조직의 다른 ACTIVE Master/Branch Admin에 대해
`GET /api/v1/admin/accounts/{id}/password-reset`의 version/generation을 확인하고,
같은 경로에 `expected_account_version`, `expected_generation`, `identity_confirmed:true`로
POST한다. 시작 즉시 옛 비밀번호와 모든 로그인이 무효화된다. 반환 링크는 본인 확인 후
개인 전달하며 일반 로그·이슈에 복사하지 않는다. `/reset#token=...`에서 대상이 직접 새 암호를
설정한 다음 새 암호로 로그인한다. 자동 로그인은 없다.

만료/전달 실패는 pending 상태를 조회한 뒤 `/reissue`에 현재 version/generation으로 명시
재발급한다. 본인 관리자 reset은 지원하지 않으며 본인 암호 변경은 C3를 사용한다.
모든 Master가 접근 불가한 경우의 운영 비상 복구는 별도 보호된 절차다.
[IAM-007 원래 계약](../docs/architecture/iam-007-password-reset-design.md)의 권한·C2·감사 경계는
유지하며 요인 관련 동작은 IAM-014를 따른다.

### 다른 Master 계정 관리 (IAM-008, 독립 인수 전)

현재 비밀번호 인증을 마친 Master는 같은 조직의 다른 Master를 관리한다.
기존 `GET /api/v1/admin/master-accounts/{id}`로 현재 version을 확인한 뒤
`PATCH .../status`에 `expected_version`, `status:DISABLED`, `POST .../restore`에
`expected_version`, `PATCH .../login-id`에 `expected_version`, `login_id`를 전달한다.
차단·ID 변경은 ACTIVE, 복구는 DISABLED에만 허용된다. 자기 대상과 역할 승격/강등은
이번 범위 밖이다. 기존 Branch Admin 관리 API의 대상 범위는 유지한다.

실제 변경은 대상의 모든 기존 로그인과 대기 setup/login/reset/비상 복구 증명을
철회한다. 암호·grant·C2와 pending 사실은 보존한다. 복구 ACTIVE는 로그인 준비
완료를 뜻하지 않는다. pending 요인은 기존 목적별 재발급·완료가 필요하다. 동일 ID
정규화 no-op은 현재 version 검증 뒤 반환하며 세션/source/감사를 변경하지 않는다.
COMMIT 결과 불명확 시 최소 상태를 다시 조회하고 최신 version으로 명시 요청한다.
자동 재시도나 옛 세션 복원은 하지 않는다.

[계약](../docs/architecture/iam-008-master-management-design.md)과
[개발 검증 결과](../docs/architecture/iam-008-master-management-results.md)를 참고한다.
관련 native 검사는 `tests/browser/master-management-checks.json`의 현재 manifest를 따른다.

## IAM-009 제한된 비상 복구 개발 절차

[기술 계약](../docs/architecture/iam-009-emergency-recovery-design.md)에 따른 AB5다.
현재 ACTIVE Master의 비밀번호를 복구하며 운영 개시/실제 운영자 분리 인수를 뜻하지 않는다.
일반 Master가 접근 가능하면 기존 password reset을 사용한다. 모든 Master 접근 불가·책임자 원본 승인,
승인자 권한/취소/기간/대상 본인/수신 경로/별도 실행자 확인은 보호된 수동 절차의 책임이다.
서로 다른 참조 문자열이나 파일 hash는 사람·승인 진위를 증명하지 않는다.

기존 전용 DB/HTTPS/비밀번호 인증 설정 외에 배포 설정의 `Y3_EMERGENCY_AUTHORITY_FILE`이 필요하다.
CLI/request로 이 권한 경로를 덮어쓰지 않는다. 기본은 root 소유 읽기 전용 파일(0400/0444),
root 소유·group/other 비쓰기 부모 경로와 symlink 금지 검사다. 실제 권한 provision은 별도 운영 작업이다.
비특권 자동 검사는 `environment=test`에서만 `Y3_EMERGENCY_TEST_AUTHORITY=true`를 사용하고
fixture UID 소유의 0700 폴더/0600 파일을 검사한다. 이 분기는 운영 OS 분리의 증거가 아니다.
production은 계속 거부한다. 다음 descriptor는 비식별 예이며 UID/org/schema는 실행 대상에 맞춘다.

```json
{
  "uid": 1000,
  "executor_ref": "qa-executor",
  "environment": "test",
  "database": "y3management_test",
  "database_schema": "iam_test_example",
  "organizations": ["00000000-0000-4000-8000-000000000001"],
  "operations": ["inspect", "execute", "status"]
}
```

명령은 실제 UID=EUID, TTY, 기존 Compose 소유권·DB identity와 database/schema/org 확인을 요구한다.
동일 schema의 웹을 운영 절차로 중지한 뒤 실행하고 종료 후 다시 시작한다. CLI가 다른 프로세스를
종료하지 않는다. `inspect`와 `status`는 GC·세션 활동·secret 조회가 없는 읽기다.

```bash
uv run --locked --env-file <보호환경파일> python -m y3management.cli emergency-recovery inspect \
  --organization-id <조직UUID> --account-id <기존MasterUUID> \
  --confirm-database y3management_test --confirm-schema <전용schema>
uv run --locked --env-file <보호환경파일> python -m y3management.cli emergency-recovery execute \
  --organization-id <조직UUID> --request-file <절대경로입력JSON> --output-file <새절대경로출력> \
  --confirm-database y3management_test --confirm-schema <전용schema>
uv run --locked --env-file <보호환경파일> python -m y3management.cli emergency-recovery status \
  --organization-id <조직UUID> --operation-id <사건UUID> \
  --confirm-database y3management_test --confirm-schema <전용schema>
```

입력은 0700 소유 부모 안의 단일 hardlink·0600 regular 파일, 최대16KiB strict JSON이며
중복/추가 key, symlink, FIFO를 거부한다. 다음 필드를 모두 명시한다.

- `operation_id`, `organization_id`, `account_id`, `environment`, `database`, `database_schema`.
- `revocation_scope`: `target_only`. `factors` 필드는 제거되어 보내면 거부된다.
- `expected`: inspect의 row/security/reset version과 password_reset_pending,
  password_ready snapshot. 최신값 자동 대체는 없다.
- `approval_ref`, `owner_ref`: 원본 승인과 책임자의 보호된 기록 참조. 원본이나 개인정보는 넣지 않는다.
- `checked_at`, `approval_valid_until`: timezone이 있는 확인 시각과 명시 실행 승인 만료.
  30분 수신자 source 수명과 별개다.
- `manual_checks`: `owner_authority_original_current_recipient_all_masters_unavailable`.
- `approval_conditions`: `issuance_only_no_additional_conditions`. 더 좁은 원본 조건은 무시하지 않고
  수동 범위 조정 전 실행하지 않는다. 두 문자열은 수동 확인 기록이며 운영 권한 자체가 아니다.
- `supersedes`: 첫 발급은 null, 이후 직전 사건 UUID. 새 operation/승인 참조/현재 snapshot이 필요하다.

성공 exit0 후에만 보호 출력의 `/emergency-recover#token=...` 링크를 본인에게 전달한다.
exit2는 COMMIT 결과 불명 또는 확인된 commit 이후 receipt/정리 실패를 구분해 알리고 파일을 유지한다.
stdout write/flush·stderr 전달·DB/guard close 실패로 이를 실행 전 실패(exit1)로 바꾸지 않는다.
status 확인 전 전달/맹목 재실행을 하지 않는다.
실행 중 프로세스가 사라진 경우도 status 확인이 먼저다. 알려진 실패 exit1은 자기 출력만 제거한다.
출력 유실·전달 실패도 기존 자격/세션을 되살리지 않으며 새 확인과 명시 재발급이 필요하다.
수신자는 새 비밀번호를 설정하고 완료 후 비밀번호로 따로 로그인한다.

0008은 영속 사건/승인 소비 이력과 일시 source를 분리한다. 사건/새 감사가 있으면 downgrade를
거부한다. 기존0001–0007·C2·타 계정 인증 행은 보존한다. 개발 검증은 `tests/test_iam_emergency*.py`,
새 HTTPS manifest는 `tests/browser/emergency-checks.json`이며 기존 manifest를 대체하지 않는다.

## 기존 비상 복구의 정상 Master 인계

같은 조직의 다른 현재 정상 Master는 만료된 최신 미완료 운영 사건을
`/api/v1/admin/master-accounts/{account_id}/emergency-recovery`에서 조회하고,
하위 `/handoff`에 새 operation ID·명시 parent·전체 snapshot·본인 확인과 정상 CSRF를 제출한다.
인계 후 유실된 링크는 같은 원본 사건 안에서 명시 재발급하며, 원 token 조회나 자동 재실행은 없다.
응답 유실/COMMIT 불명은 하위 `/{operation_id}` 상태 조회로 확인한다.
수신자는 `/emergency-recover`에서 직접 비밀번호를 설정한다. 현재 Master 권한·자기 대상 금지·
대상 최신 version·원래 기한·계보를 매번 다시 확인한다.

과거 사건은 원래 factors/승인/부모/완료 사실을 보존한다. 전환 시 적격으로 기록된
최신 미완료 password/both 사건만 새 비밀번호 사건으로 이어질 수 있다. passkey-only·완료·
stale 사건을 재기준화하지 않는다. 전환 후 계정 보안 사실이 바뀌면 새 현재 정책 복구가 필요하다.
운영 CLI의 권한·원본 수동 승인 조건은 유지한다. [IAM-014 전환 계약](../docs/architecture/iam-014-password-only-transition.md)을 따른다.

## WORKFORCE-001 최초 등록

현재 관리자 비밀번호 로그인 후 `/trainers`에서 이름·전화·Home·Rate·Fixed Amount·Base Salary·
명시 시작 월을 함께 입력한다. 계정은 발급하지 않는다. 금액은 정확한 정수 문자열이며
빈 값은 0이 아니다. 기존 8192-byte 요청 예산과 CSRF/HTTPS를 유지한다.
새 등록은 활성 Home만, 기존 조회/동일 operation replay는 비활성 Home도 현재 Scope 아래
허용한다. 결과 불명 시 operation 상태 조회/같은 명령 재시도를 사용하고 새 operation으로
자동 재시도하지 않는다. 최초 생성자/snapshot/두 typed 감사는 replay에서 보존한다.

신규 migration `0010_workforce_initial`은 파일명과 구별되는 22자 revision이다. 기존
0001–0009/env는 유지한다. 신규 업무 이력 또는 비활성/변경된 Branch 사실이 있으면
downgrade를 거부한다. 자세한 계약은
[WORKFORCE-001](../docs/architecture/workforce-001-initial-registration-design.md)을 따른다.
검증은 기존 소유 QA fixture를 사용한다. `test_workforce*.py`의 정책/PG/native 검사를
구분하고 전체 독립 회귀 결과와 개발 부분 검증을 혼동하지 않는다.


## IAM-011 Trainer 로그인 (개발 검증 단계)

Master 또는 현재 Home Branch Admin은 `/trainers`에서 활성 Trainer의 계정을 명시적으로
발급한다. 기존 계정 연결/역할 추가는 지원하지 않는다. 비활성 Home도 현재 Scope 아래 발급 가능하다.
초기 링크는 첫 응답에만 나타나며 상태 확인/동일 명령 재시도에는 비밀을 반환하지 않는다.
결과 불명 시 상태 확인 후 PENDING_SETUP에서만 명시 재발급한다. 재발급은 이전 링크를 폐기한다.

수신자는 `/trainer-activate#token=...`에서 본인 비밀번호를 설정하고 `/login`으로 로그인한다.
Trainer-only는 비밀번호 인증 후 `/account`에서 자기 정보·암호 변경·로그아웃을 사용한다.
관리자·혼합 역할도 같은 비밀번호 로그인 경로를 사용한다. Trainer 비활성 중 설정/로그인은 거부하며
원래 링크 만료를 연장하지 않는다. 초기 링크·암호·Cookie를 QA 로그나 일반 문서에 복사하지 않는다.

새 migration `0011_iam_trainer_login`은 binding/operation/source/typed audit를 추가한다.
새 이력이 있으면 downgrade를 거부한다. `test_iam_trainer*.py`는 기존 소유 QA fixture를
재사용한다. native 검사는 기존 TLS/NSS/cleanup helper의 Trainer 분기를 이용한다.
부분 개발 검사와 독립 전체 회귀·운영 인수를 구별한다.

## IAM-012 기존 계정 Trainer 역할 (2026-10-30)

[제한 계약](../docs/architecture/iam-012-trainer-roles-design.md)과
[개발 결과](../docs/architecture/iam-012-trainer-roles-results.md)를 따른다. 기존 계정의 정확한
Login ID를 확인하고 동일인 확인 후 Trainer 역할을 연결한다. 회수/재부여는 같은 불변 쌍에만 적용한다.
실제 역할 변경은 대상 모든 로그인을 종료하며 관리자·암호·계정 상태는 보존한다.
PENDING_SETUP 재부여 후 새 초기 링크는 별도 명시 발급이다. 응답 유실 시 작업 UUID를 보관해
재로그인 후 역할 작업 결과 조회에 입력한다. 결과 조회는 현재 권한을 다시 확인하며 자동 재전송하지 않는다.

0012는 기존 binding을 grant/version1로 backfill한다. 이후 역할 이력 또는 보존할 epoch 사실이
있으면 downgrade를 거부한다. 기존 migration을 수정하거나 이력을 지워 내려가지 않는다.
개발 대상 실행과 독립 전체 인수를 구분하며 기존 QA fixture와 WSL 검사 절차를 유지한다.


### WORKFORCE-003 현재 Home 변경

현재 runtime은 `0019_workforce_trainer_home`과 기존 policy 2/target14 조합만 받는다.
과거18 실행본은 실제18 schema로 검사하며, current19를18에 연결하거나 원래18을19에
연결하면 시작을 거부한다. 0001–0018 파일을 변경해 현재 계약을 소급하지 않는다.

Master의 같은 조직 Trainer Home 변경은 `POST /api/v1/admin/trainers/{id}/home`이다.
`operation_id`, `destination_home_branch_id`, `expected_trainer_version` 및
UUID `X-Y3-Expected-Actor`를 전달한다. 작업 조회도 같은 헤더와 원래 Actor의 현재 Master
권한이 필요하다. 결과의 committed 값은 원래 처리 사실이며 `current_state`는 현재 사실이다.
불명 응답은 원래 UUID로 대사하고 새 이동으로 자동 재시도하지 않는다.

기존 자료의 Home origin은 migration 시점 관측이며 과거 연속 소속을 추정하지 않는다.
등록 snapshot·IAM 원본과 독립 역할은 보존한다. downgrade는 Home receipt(no-op 포함)와
이력/감사 소실을 거부하고, 등록 origin은 원래 snapshot/등록/감사에 정확히 중복되는 경우에만
안전하게 제거한다. W1만의 version 증가는 Home 이동으로 판정하지 않는다.

선정 검사는 `tests/test_workforce_home.py`, `tests/test_workforce_home_storage.py`와
기존 `test_workforce_native`/`browser/workforce-checks.json`에 있다. 전용 schema/프로세스의
정리는 기존 pytest QA fixture를 따른다. 실제 검증 범위·실패·동결 SHA는 해당 QA 실행 보고를 따른다.


### WORKFORCE-004 보상 설정 조회·Rate/Fixed 변경

현재 runtime의 schema head는 `0020_workforce_compensation`이며 기존 policy2/target14를 유지한다.
현재 코드와 원래19 실행본은 서로 다른 head에서 시작을 거부한다. 원래0001–0019를 수정하지 않는다.

기등록 Trainer의 별도 `/api/v1/admin/trainers/{id}/compensation` GET/POST와
`compensation-history` GET, `/api/v1/admin/trainer-compensation-operations/{uuid}` GET을 제공한다.
신규 네 경로는 UUID `X-Y3-Expected-Actor`와 현재 Master/대상 현재 Home 관리 Branch Admin 권한을 확인한다.
독립 관리 Scope 안 본인 겸임도 허용한다. 기본 목록/identity·계정 응답은 보상값을 공개하지 않는다.

Rate/Fixed 변경에는 두 명시 값과 operation UUID, `expected_compensation_version`,
`expected_trainer_version`이 필요하다. 실제 변경만 보상 version을 증가시키고 Trainer/IAM 상태는 보존한다.
Rate0~100 정수, Fixed0원 이상 정확한 정수원 문자열(기존1024자리 표현 범위)을 사용한다.
최초 일반 기본급 금액·시작월은 읽기만 제공하며 Base일정/PT 지급/월 정산 변경은 포함하지 않는다.

이력은 원래 초기 감사의 시각/전후값과 새 변경을 보상 version ASC로 제공한다.
최초 before없음과 명시0은 구분한다. receipt의 committed 값은 당시 사실이며 별도 현재 조회를 덮지 않는다.
불명 응답은 원래 UUID로 대사하고 자동 새 명령을 만들지 않는다. 신규 receipt(noop 포함)/변경·감사가
남으면0020 downgrade를 거부한다. 최초값과 정확히 중복되는 보상 version1 metadata만 안전하게 제거한다.

새 검사는 `test_workforce_compensation*.py`와 기존 workforce native manifest에 있으며,
하위 역사 guard는 WF4-local 실제20→19 inverse adapter 뒤 원래 guard를 실행한다.
공통 fixture/원래 migration·역사 harness와 소유 QA 정리 절차는 유지한다.


### WORKFORCE-005 일반 기본급 일정

현재 schema head는 `0021_workforce_base_schedule`이다. 원래20 실행본과 현재21은
각자 정확한 schema에서만 시작한다. 최초 등록 snapshot과 Rate/Fixed 이력은 보존한다.
`base-schedule` 조회는 명시 기준 월의 일반 설정과 서버 한국 기준 월을 반환하며,
실제 지급액·확정 월·수동 월 기본급을 계산하지 않는다. 최초 시작월 이전은 설정 없음이다.
미래 일정의 등록·금액 수정·취소는 독립 Base ledger와 Trainer version CAS를 사용한다.
취소된 금액은 예정 이력이며 적용 금액이 아니다. 취소 후 같은 월 등록은 새 logical ID다.
작업 UUID/현재 Actor 헤더로 불명 결과를 대사하며 자동 재전송하지 않는다.
일정/이력의 다음 페이지는 ledger·서버월(일정은 기준월도)을 고정하고 불일치면 새로 조회한다.

새0021은 최초 설정 metadata만 역변환하며 새 receipt(noop 포함)/일정/감사·ledger정보 손실을
거부한다. 원래0001–0020 및 역사 helper는 보존하고 WF5-local 실제 inverse 후 원래 guard를 검사한다.
선정 검사는 `test_workforce_base*.py`, 기존 workforce native54와 별도 짧은 Base native mode다.
기존 TLS/NSS/소유권/90초/정리는 동일 fixture를 유지한다. 개발 부분 결과와 독립 검증을 구별한다.


## PT-001 Catalog (0022)

현재 같은 Organization Master의 `/products`에서 공통 PT 상품을 등록·조회·정보 수정·판매중단한다.
이 화면은 상품명/정수 원 가격/양수 정수 횟수/지급방식/서비스 여부를 명시 입력한다.
가격·횟수는 API와 화면에서 정확한 십진 문자열이며 횟수의 DB 표현 범위는 bigint다.
서비스는 FIXED_AMOUNT만 가능하고, 일반 FIXED_AMOUNT도 가능하다. 처음 판매 중이며 중단 후 수정해도 중단이다.
Product는 Trainer 지급률·고정 지급액·기본급을 갖지 않는다. Pass 발급·사용·정산/판매재개·삭제는 후속이다.

`/api/v1/admin/products` GET/POST, `/{id}` GET/POST, `/{id}/stop` POST와
`/api/v1/admin/product-operations/{uuid}` GET을 제공한다. 성공 쓰기는200이며 모든 신규 API에
현재 Actor UUID `X-Y3-Expected-Actor`, 쓰기에 기존 Origin/CSRF가 필요하다.
상품 version CAS와 원래 Actor·UUID·명령 전체에 결속한 receipt를 사용한다.
원래 성공 결과와 현재 조회는 분리하며 저장 응답이 불명확하면 같은 작업번호로 대사한다.
미확정 작업 동안 새 작업은 차단한다. 목록은 created_at/id 순서로 한 요청 안에서 일관되고 페이지 간 고정 snapshot은 아니다.

0022는 기존0001–0021과 원래 RF/Base/Home/IAM 사실을 변경하지 않는다. 새 Catalog 사실이 하나라도 있으면
파괴 downgrade를 거부한다. 빈 Catalog만21로 역변환한다. 현재 앱은 정확0022에서만 인증 업무를 실행한다.
검사는 기존 `bash check.sh fast`와 소유권 검증된 전용 PostgreSQL fixture를 사용한다.
Catalog 선택은 `tests/test_pt_catalog.py`, `tests/test_pt_catalog_storage.py`,
`tests/test_pt_catalog_browser.py`이며 native는 기존 신뢰 HTTPS runner의22-key Catalog profile이다.
최종 실행 성적·미실행 범위는 실행별 `.local/qa/` 근거를 따른다.

## MEMBERSHIP-001 회원 기본관리 (0023)

현재 Master의 자기 Organization, Branch Admin의 관리 Branch, Operator의 단일 업무 Branch에 있는 회원의
최소 편집대상 목록/상세·등록·이름/국내 휴대전화 수정을 제공한다. `/members`는 로그인 또는 내 계정의 회원 관리 링크로 들어간다.
BA(A)+Operator(B)는 각 일치 역할로 두 범위를 사용한다. 상태 변경은 Master·현재 Home Branch Admin만 가능하다.
Member/기존 Home 비활성에도 이름·전화 수정은 허용하고 각각의 상태를 유지한다. 새 비활성 Home 배정은 불가다.

이름·전화·단일 Home은 필수다. 전화는 국내010 휴대전화와 같은 국내번호의 +82 표기를 canonical11자리로 정규화한다.
번호 중복을 허용하며 각각 다른 Member UUID로 식별한다. 자동 병합·Member 로그인·타 지점 발급용 검색은 없다. Home 이동은 아래 후속 증분을 따른다.
`/api/v1/admin/members` GET/POST, `/{id}` GET/POST, `/{id}/deactivate`·`/reactivate` POST,
`/api/v1/admin/member-operations/{uuid}` GET와 `/api/v1/admin/member-branches` GET을 사용한다.
현재 Actor UUID 헤더와 쓰기의 Origin/CSRF가 필요하며 version CAS·원 Actor/명령 전체의 operation receipt로 결과를 대사한다.
원래 확정 사실과 fresh 현재값은 다르다. 읽기/no-op/replay는 활동을 갱신하지 않는다.

현재 앱은 정확0029에서만 인증 업무를 실행한다. 원래0001–0022·정책2/target14와 모든 기존 업무 행을 보존한다.
Membership가 비어 있을 때만22로 lossless inverse를 허용하며 receipt/no-op 등 새 사실도 파괴 downgrade를 막는다.
검사는 기존 fast와 전용PG fixture를 사용한다. 새 파일은 `test_membership_policy.py`, `test_membership.py`,
`test_membership_storage.py`, `test_membership_browser.py`이며 native는 기존90초 runner의 독립 Membership/경합/Scope profile이다.
실제 실행/실패·미실행/독립 인수 경계는 [결과](../docs/architecture/membership-001-basic-management-results.md)를 따른다.

### 일반 Member Home 이동 (0024, 독립 검증 대기)

`POST /api/v1/admin/members/{id}/home`은 원 Actor·operation UUID·현재 Member version·목적 Home을 묶는다.
현재 Home BA/동일 조직 Master만, 활성 동일 조직 목적지로 이동한다. 비활성 Member/출발 Home도 허용하며 상태와 다른 값을 유지한다.
별도 `/home-candidates`는 해당 현재 관리 Member의 최소 목적지 후보만 제공한다. 기존 IAM/신규 배정 Scope는 그대로다.
초기 성공은 PII 없는 최소 ACK, `/admin/member-home-operations/{uuid}`와 replay는 원 Actor+현재 Home 관리자 인가다.
이동으로 권한을 잃은 출발 BA는 ACK 유실 후404를 실패로 확정하지 않고 UI의 명시 확인을 통해 현재 목록으로 복귀한다.
활성 동일 Home은 CAS no-op이며 버전/Audit/touch가 없다. 0024는 기존23 행/column을 변경하지 않고 이동/no-op 이력이 있으면23 downgrade를 거부한다.

## 기본 PT 이용권 발급 (0025, 독립 검증 대기)

`/passes`에서 허용 발급 지점·기존 활성 Member·활성 Trainer·판매 상품을 명시 선택한다.
Member 부분검색은 PII가 URL에 남지 않는 POST `/api/v1/admin/pass-issuance/members/search`이며,
`POST /api/v1/admin/passes`는 원 Actor/UUID/선택 version을 묶어 원자적으로1건을 발급한다.
`GET /api/v1/admin/pass-operations/{uuid}`는 현재 Issued Scope의 원 Actor에게 불변 발급 결과만 제공한다.
초기 담당/상품 조건/최초 잔여/최종 발급 시각은 이후 상태의 현재값이 아니다. 재시도는 같은 UUID로 대사하고 시각/감사/잔여를 바꾸지 않는다.
Trainer 업무 활성은 Home 활성·계정 로그인 가능 여부와 독립이다. 조정/만료/교체/실제 PT·정산은 별도다.

## 이용권 수동 만료/해제 (0026, 독립 검증 대기)

관리자의 `/pass-management`는 현재 Issued Branch 관할 Pass의 최소 목록/UUID 상세를 제공한다.
`POST /api/v1/admin/pass-management/passes/{uuid}/expiration`은 필수 사유·현재 상태 version·원 Actor/UUID로
수동 만료 또는 같은 Pass의 해제를 처리하며 원본/잔여를 유지한다. Operator Scope는 관리자 Scope에 합치지 않는다.
기존 Pass에는 신규 발급의 Branch/Member/Trainer 활성·상품 판매 조건을 적용하지 않는다.
별도 상태 버전/시각·typed Audit는 보존하고 `/api/v1/admin/pass-state-operations/{uuid}` 대사는 현재 관할 원 Actor만 허용한다.
실제 PT/조정/담당 교체·지원·정산은 추가하지 않았다.

## 이용권 수동 횟수 조정 (0027, 독립 검증 대기)

`/pass-management`에서 현재 Issued Master/BA가 필수 사유와 signed 정수 증감량을 입력한다.
`POST /api/v1/admin/pass-management/passes/{uuid}/adjustments`는 현재 state/balance version·원 Actor/UUID를 묶는다.
결과 음수는 거부하고0을 허용하며 delta0은 no-op다. 비활성 Issued Branch·수동 만료 상태도 허용하고 만료를 해제하지 않는다.
수량은 정밀 decimal 문자열/DB numeric/UI BigInt이며 별도 업무 상한은 없다. 원 발급 조건/최초 잔여와 과거 만료 영수증의 잔여는 고정이다.
`/api/v1/admin/pass-adjustment-operations/{uuid}`는 원 명령 결과와 현재 상세를 구분해 대사한다.


## 기존 Pass 담당 교체 (0028, 독립 검증 대기)

`/members`의 현재 Home 관리자 화면에서 Pass와 현재 담당을 고르고 업무상 활성 Trainer로 교체한다.
최소 조회는 `/api/v1/admin/members/{member}/passes`와 `assignment-trainers`, 명령은
`/api/v1/admin/members/{member}/passes/{pass}/trainer`, 원 Actor 대사는
`/api/v1/admin/pass-assignment-operations/{operation}`다. 비활성 기존 Member/Home·소진/만료와
대상 Home/IAM 상태는 독립이며 Issued/Operator scope로 현재 Home 관리자 인가를 대체하지 않는다.
담당 원본·잔여/만료·과거 업무는 보존하고 추가 필수 사유/과거 PT·지원·정산 기능은 도입하지 않는다.


## 개별 지원 지정·해제 (0029, 독립 검증 대기)

`/members`의 현재 Home 관리자 패널에서 개별 지원을 관리한다.
`/api/v1/admin/members/{member}/supports`와 `support-trainers`는 최소 관리 조회/후보이며,
`supports/{trainer}`의 GET/POST는 현재 pair 조회/명령, `/api/v1/admin/member-support-operations/{operation}`는
원 Actor의 현재 Home 관리자 인가를 유지하는 대사다. 최초 pair CAS0·현재 Member version·신규 Trainer version을
결속하고 해제는 업무/IAM/Home 상태와 독립이다. 지원 이력은 별도 순번과 TZ-aware 실제 확정 시각을 보존하며
그 자체로 Trainer 일반 회원 조회·PT·과거 수업·지급/정산 API를 추가하지 않는다.
