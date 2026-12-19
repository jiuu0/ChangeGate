# ChangeGate — 서버·네트워크 장비 변경 작업 신청·승인 관리 시스템

서버·스위치·방화벽 같은 장비의 변경 작업(점검, 패치, 설정 변경, 배포)을 **신청 → 승인 → 수행 → 결과 기록** 흐름으로 관리하는 웹 서비스입니다.
핵심 규칙인 **"같은 장비에 승인된 작업 시간은 겹칠 수 없다"**를 응용 프로그램이 아니라 PostgreSQL의 범위 타입(`tstzrange`)과 `EXCLUDE` 제약조건으로 DB가 직접 보장해서, 두 승인자가 동시에 승인해도 한 건만 확정됩니다.
주요 기능: 로그인과 역할별 권한, 변경 작업 신청·수정·취소, 승인·반려, 작업 시작·결과 기록, 장비별 일정표, 신청 검색, 처리 이력과 작업 통계.

- 데이터베이스체제 텀프로젝트 (2026-2학기, 1인 팀) · 양지우
- **저장소**: https://github.com/jiuu0/ChangeGate
- **시연 동영상**: https://youtu.be/Z18PG1u2POo
- **최종 보고서**: [`docs/ChangeGate_report.pdf`](docs/ChangeGate_report.pdf)

## 실행 환경

| 항목 | 버전·내용 |
|---|---|
| DBMS | **PostgreSQL 16** (`btree_gist` 확장 사용, PostgreSQL 기본 contrib 모듈) |
| 언어 | **Python 3.11 이상** (Python 3.13에서 테스트) |
| 라이브러리 | psycopg 3 (`psycopg[binary]`), Flask 3 (Werkzeug 포함) — `src/requirements.txt` |
| DB 설계 | 테이블 6개, 3NF, PK·FK·UNIQUE·CHECK·EXCLUDE |
| 동시성 | READ COMMITTED + `SELECT … FOR UPDATE` + version 낙관적 잠금 + EXCLUDE 제약, 교착 상태 재시도 |
| 검증 | 자동 테스트 10개 (`src/tests/run_tests.py`) 모두 통과 |

## 왜 ChangeGate가 필요한가

장비 변경 작업에서 가장 위험한 사고는 **같은 장비에 두 작업이 같은 시간에 실행되는 것**입니다. 예를 들어 코어 스위치 펌웨어 업그레이드(02~04시)와 VLAN 설정 변경(03~05시)이 둘 다 승인되면, 03~04시에 두 작업이 한 장비에서 부딪혀 장애로 이어질 수 있습니다. 기존 방식과 도구는 이 겹침을 **찾아서 사람에게 보여 주지만**, 승인 자체를 막지는 않습니다.

| 방식 | 겹침 처리 | 한계 |
|---|---|---|
| 메신저·엑셀 | 담당자가 눈으로 확인 | 확인을 빠뜨리거나, 두 승인자가 동시에 승인하면 둘 다 통과 |
| ServiceNow Change Management | 같은 CI에 이미 잡힌 변경이 있으면 충돌 목록으로 표시하고, 사람이 일정을 바꿔 해결 ([문서](https://www.servicenow.com/docs/r/MlbQAgTiiiMOLOw9T36wJg/tgYua5qvfxtL8Riv1kz3Nw)) | 충돌은 경고이고 무시하고 진행할 수도 있음. 대규모 상용 ITSM 플랫폼이라 작은 팀에는 무거움 |
| Jira Service Management | 변경 캘린더에서 변경 관리자가 겹치는 일정을 검토 ([Atlassian](https://success.atlassian.com/solution-paths/itsm/itsm-complete/manage-change-risk)) | 2024년 10월부터 변경 관리는 Premium 이상 요금제 기능 ([Atlassian](https://support.atlassian.com/jira-service-desk-cloud/docs/coordinate-changes-with-a-calendar)). 겹침을 막으려면 자동화 규칙을 따로 만들어야 함 |
| **ChangeGate** | **DB의 EXCLUDE 제약이 겹치는 승인을 저장 단계에서 거부** | 아래 "한계" 참고 |

ChangeGate가 필요한 이유는 세 가지입니다.

1. **규칙을 사람이 아니라 DB가 보장합니다.** 기존 도구는 충돌을 알려 주고 판단을 사람에게 맡깁니다. ChangeGate는 "같은 장비에 승인된 작업 시간은 겹칠 수 없다"를 EXCLUDE 제약으로 선언했습니다. 화면, CLI, SQL 중 어떤 경로로 저장해도 겹치는 승인은 DB가 거부합니다.
2. **동시에 승인해도 안전합니다.** 프로그램에서 조회한 뒤 저장하는 방식은 그 사이 다른 승인자가 끼어들면 둘 다 통과합니다. EXCLUDE 제약은 커밋되지 않은 승인까지 고려해 뒤 트랜잭션을 기다리게 한 뒤 거부합니다. 자동 테스트에서 동시 승인 경쟁을 20번 반복해도 매번 한 건만 확정됐습니다(TEST-03).
3. **작은 인프라 팀이 바로 쓸 수 있습니다.** PostgreSQL과 Python만 있으면 설치할 수 있고, 별도 라이선스가 필요 없습니다. 신청부터 승인, 수행, 결과 기록, 이력까지 한 트랜잭션 단위로 기록되어 감사 추적도 됩니다.

**한계**: 장비 사이의 의존 관계(예: 코어 스위치 아래 서버)와 변경 금지 기간은 아직 검사하지 않습니다. 장비 의존 관계 테이블과 변경 금지 기간 테이블을 추가하면 같은 EXCLUDE 방식으로 확장할 수 있습니다.

## 저장소 구성

```
README.md
.env.example            접속 정보 형식 (비밀번호 자리는 비어 있음)
.gitignore              .env, 가상환경 등 제외
docs/
  ChangeGate_user-scenario.md   사용자 시나리오, 시스템 구조, UML
  ChangeGate_erd.pdf            ERD와 테이블 정의
  ChangeGate_spec.xlsx          요구사항·기능·함수·질의·테스트 명세 (테스트 실제 결과 포함)
  ChangeGate_report.tex / .pdf  최종 보고서 (XeLaTeX)
  usecase.pdf, seq_*.png, demo_*.png   보고서에 넣은 그림 (보고서와 같은 폴더라 그대로 다시 컴파일됨)
sql/
  schema.sql            테이블·제약조건·인덱스 생성 (다시 실행하면 초기화)
  seed.sql              가상 초기 데이터: 부서 4, 사용자 8, 장비 51, 신청 10,002건, 이력 약 34,000건
src/
  requirements.txt
  changegate/
    db.py               DB 연결(.env 또는 환경변수), 오류 클래스, 교착 상태 재시도
    services.py         기능 함수 FUNC-01~16과 SQL QRY-01~19 (명세서와 1:1 대응)
    web.py              Flask 웹 화면
    cli.py              명령줄 도구 (시연·테스트용)
    templates/, static/ 화면 템플릿과 스타일
  tests/
    run_tests.py        명세서 TEST-01~10 자동 실행
    web_check.py        브라우저로 화면 흐름 점검 (Playwright 필요)
    explain_schedule.sql  장비별 일정 조회 실행 계획을 인덱스 사용/미사용으로 비교
slides/                 발표자료
```

## 실행 절차

명령은 모두 **저장소 최상위 폴더**에서 시작합니다. PostgreSQL 16과 Python 3.11 이상이 설치되어 있어야 합니다.

### 1. 스키마 생성

```bash
createdb changegate
psql -d changegate -f sql/schema.sql
```

원격 DB(예: 실습 서버)라면 접속 옵션을 붙입니다. 비밀번호는 실행할 때 직접 입력합니다.

```bash
psql -h <호스트> -U <DB사용자> -d <DB이름> -f sql/schema.sql
```

> `CREATE EXTENSION btree_gist`에서 권한 오류가 나면 관리자 계정으로 한 번만 실행해 주세요: `psql -d changegate -c "CREATE EXTENSION btree_gist;"`

### 2. 초기 데이터 입력

```bash
psql -d changegate -f sql/seed.sql
```

날짜는 실행 시점을 기준으로 만들어지므로, 언제 실행해도 과거 이력과 앞으로의 일정이 함께 생깁니다. 모든 시연 계정의 비밀번호는 `changegate123`입니다.

### 3. 접속 정보 설정

```bash
cp .env.example .env
```

`.env`를 열어 `DB_USER`, `DB_PASSWORD` 등을 채웁니다. `.env`는 `.gitignore`에 들어 있어 저장소에 올라가지 않습니다. 환경변수 `CG_DSN`(예: `export CG_DSN="dbname=changegate user=postgres"`)을 설정하면 `.env`보다 먼저 사용합니다.

### 4. 프로그램 실행

```bash
cd src
python3 -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
flask --app changegate.web run       # http://127.0.0.1:5000
```

원격 서버에서 외부 접속을 허용하려면 `flask --app changegate.web run --host 0.0.0.0 --port <포트>`로 실행합니다.

| 시연 계정 (비밀번호 `changegate123`) | 역할 |
|---|---|
| `park_req`, `choi_req`, `jung_req`, `han_req` | 신청자 |
| `kim_approver`, `lee_approver`, `yoon_approver` | 승인자 |
| `admin` | 관리자 (장비 등록 + 승인자 기능) |

### 5. 자동 테스트

```bash
cd src
python tests/run_tests.py            # TEST-01~10. 매 테스트 전에 sql/schema.sql + sql/seed.sql로 DB를 초기화합니다
```

## 시연 상황별 실행 방법

아래 명령은 `src/` 폴더에서 실행합니다. CLI는 비밀번호를 환경변수 `CG_PASSWORD`에서 읽습니다.

```bash
cd src
export CG_PASSWORD=changegate123
alias cg="python -m changegate.cli"
```

시연 전에는 `psql -d changegate -f ../sql/schema.sql && psql -d changegate -f ../sql/seed.sql`로 DB를 초기화합니다. 신청 #1(02:00~04:00)과 #2(03:00~05:00)는 같은 장비 `core-sw-01`에서 시간이 겹치는 대기 상태 신청입니다.

### ① 정상 실행과 결과 검증

```bash
cg --user kim_approver approve 1 --version 1
cg --user park_req start 1
cg --user park_req result 1 SUCCESS "<작업일> 02:05" "<작업일> 03:40" --note "정상 완료"
cg --user park_req show 1
```

기대 결과: 상태가 PENDING → APPROVED → IN_PROGRESS → COMPLETED로 바뀌고, 처리 이력 4건과 결과 1건이 보입니다. 웹에서는 `park_req`로 신청 → `kim_approver`로 승인 → `park_req`로 작업 시작·결과 기록을 같은 순서로 진행합니다.

### ② 동시 트랜잭션 (겹치는 작업 동시 승인)

터미널 두 개를 엽니다. 시연용 대기 지점 `CG_PAUSE_POINT`가 첫 번째 승인을 커밋 전에 5초 멈춥니다.

```bash
# 터미널 1
CG_PAUSE_POINT=approve_after_update:5 python -m changegate.cli --user kim_approver approve 1 --version 1
# 터미널 2 (터미널 1이 멈춰 있는 동안)
python -m changegate.cli --user lee_approver approve 2 --version 1
```

기대 결과: #1만 승인됩니다. #2는 #1이 커밋될 때까지 기다린 뒤 "같은 장비에 이미 승인된 작업과 시간이 겹칩니다" 오류로 거부되고 PENDING으로 남습니다. 웹에서는 `CG_PAUSE_POINT=approve_after_update:5 flask --app changegate.web run`으로 실행한 뒤 일반 창과 시크릿 창에서 두 승인자로 각각 승인합니다.

같은 신청을 두 화면에서 고치는 갱신 손실 방지는 DB를 다시 초기화한 뒤 다음과 같이 확인합니다.

```bash
cg --user park_req edit 1 --version 1 --start "<작업일> 06:00" --end "<작업일> 08:00"   # 성공, version 2
cg --user park_req edit 1 --version 1 --start "<작업일> 09:00" --end "<작업일> 10:00"   # "다른 사용자가 먼저 수정" 오류
```

### ③ 잘못된 입력

```bash
cg --user park_req request 2 "설정 변경" CONFIG LOW "<작업일> 04:00" "<작업일> 03:00" --rollback "원복"     # 종료가 시작보다 이름
cg --user park_req request 2 "설정 변경" CONFIG URGENT "<작업일> 03:00" "<작업일> 04:00" --rollback "원복"  # 허용되지 않는 위험도
```

기대 결과: 둘 다 오류 메시지로 거부되고 `change_request` 행 수가 바뀌지 않습니다.

### ④ 실행 중 중단과 롤백

```bash
CG_FAIL_POINT=approve_after_update python -m changegate.cli --user kim_approver approve 1 --version 1
echo $?                                                         # 137
psql -d changegate -c "SELECT request_id, status, approver_id, version FROM change_request WHERE request_id = 1;"
psql -d changegate -c "SELECT count(*) FROM change_status_history WHERE request_id = 1;"
```

기대 결과: 승인 UPDATE 직후, 이력 저장과 커밋 전에 프로세스가 강제 종료됩니다. PostgreSQL이 트랜잭션을 자동 롤백하므로 #1은 PENDING·approver_id 없음·version 1, 이력 1건 그대로입니다.

`CG_PAUSE_POINT`와 `CG_FAIL_POINT`는 예외 상황을 재현하는 시연용 설정이며, 설정하지 않으면 아무 동작도 하지 않습니다. `<작업일>`에는 `2026-12-25`처럼 날짜를 넣습니다.

## 설계 요점

- **시간 충돌 방지**: `EXCLUDE USING gist (device_id WITH =, planned_period WITH &&) WHERE (status IN (확정 상태))`. 겹치는 승인이 동시에 들어오면 나중 트랜잭션이 앞 트랜잭션의 커밋을 기다렸다가 `23P01`로 실패하고 전체 롤백됩니다.
- **원자성**: 상태 변경·승인자 기록·이력 저장(결과 기록 시 결과 행 포함)을 하나의 트랜잭션으로 묶습니다. 중간에 프로세스가 죽어도 커밋 전이면 PostgreSQL이 자동 롤백합니다.
- **잠금 전략**: 승인·반려·취소처럼 짧은 처리는 `SELECT … FOR UPDATE`(비관적 잠금), 사용자가 화면을 오래 여는 수정은 `version` 조건부 UPDATE(낙관적 잠금).
- **격리 수준**: READ COMMITTED. 정합성은 행 잠금과 DB 제약이 보장하므로 SERIALIZABLE은 재시도만 늘립니다.
- **SQL 인젝션 방지**: 모든 값은 자리표시자(`%s`)로 전달하고, 정렬 컬럼은 정해진 목록에서만 고릅니다. 비밀번호는 PBKDF2 해시, 웹 POST 요청은 CSRF 토큰을 확인합니다.
- **인덱스와 EXPLAIN**: 장비별 일정 조회가 EXCLUDE 제약의 GiST 인덱스를 써서 10,002행 대신 37행만 읽습니다(약 0.5 ms, 순차 탐색 약 1.8 ms). psycopg가 작은 정수를 `smallint`로 보내 인덱스 조건이 빠지던 문제를 `%s::integer`로 고쳤습니다.
