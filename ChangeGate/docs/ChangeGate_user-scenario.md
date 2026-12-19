# 사용자 시나리오 — ChangeGate: 서버·네트워크 장비 변경 작업 신청·승인 관리 시스템

| 항목 | 내용 |
|---|---|
| 팀명 | ChangeGate |
| 팀원 (이름/학번) | 양지우 / 20231111953 |
| 제출일 | 2026-11-30 |
| 문서 버전 | v1 |

## 1. 프로젝트 개요

기업의 인프라 담당자는 서버·스위치·방화벽 같은 장비에 점검, 보안 패치, 설정 변경, 배포 작업을 수시로 진행하지만, 작업 일정을 메신저나 엑셀로 관리하면 같은 장비에 두 작업이 겹치거나 승인 없이 작업이 진행되고, 결과 기록이 누락되는 문제가 생긴다. ChangeGate는 변경 작업의 **신청 → 승인 → 수행 → 결과 기록** 흐름을 데이터베이스로 관리하는 시스템이다. 장비, 사용자, 변경 신청, 상태 변경 이력, 작업 결과를 관리하며, 핵심 업무 규칙은 **"같은 장비에 승인된 변경 작업의 시간은 서로 겹칠 수 없다"**이다. 이 규칙을 응용 프로그램의 검사에만 맡기지 않고 PostgreSQL의 범위 타입(`tstzrange`)과 `EXCLUDE` 제약조건으로 DB가 직접 보장하므로, 두 승인자가 동시에 승인해도 겹치는 작업은 한 건만 확정된다.

## 2. 사용자

| 사용자 | 설명 | 데이터 접근 범위 |
|---|---|---|
| 신청자 (REQUESTER) | 장비 작업을 계획하고 수행하는 인프라·개발 담당자 | 장비·신청 조회, 본인 신청의 등록·수정·취소, 본인 작업의 시작·결과 기록 |
| 승인자 (APPROVER) | 작업의 위험도와 일정을 검토하는 팀장·변경관리 담당자 | 장비·신청·통계 조회, 다른 사람 신청의 승인·반려 (본인 신청은 승인 불가) |
| 관리자 (ADMIN) | 시스템 운영자 | 승인자 권한 + 장비 등록, 모든 신청의 취소·작업 처리 |

## 3. 시나리오

### SC-01. 변경 작업 신청부터 결과 기록까지 (정상 흐름)

- **사용자**: 신청자 박신청(`park_req`), 승인자 김승인(`kim_approver`)
- **상황**: 웹서버 `web-01`에 OpenSSL 보안 패치를 새벽 1시~2시에 적용해야 한다.
- **목표**: 작업을 신청해 승인받고, 작업 후 결과를 남겨 처리 이력 전체를 추적할 수 있게 한다.

**진행 흐름**

1. 박신청이 로그인한다. 프로그램은 `app_user`에서 아이디를 조회하고 비밀번호 해시를 검증한다. (QRY-01)
2. 박신청이 대상 장비, 작업 시간(2026-12-03 01:00~02:00), 작업 유형(PATCH), 위험도(MEDIUM), 롤백 계획을 입력해 신청한다. 프로그램은 하나의 트랜잭션에서 장비가 사용 중(ACTIVE)인지 확인하고(`device`, QRY-04), `change_request`에 상태 PENDING·version 1로 행을 추가하고(QRY-05), `change_status_history`에 "신청 등록" 이력을 남긴다(QRY-06).
3. 김승인이 승인 대기 목록을 연다. 프로그램은 PENDING 신청과 함께, 같은 장비에 이미 승인된 작업과 시간이 겹치는지(`has_conflict`)를 서브쿼리로 보여 준다. (QRY-15)
4. 김승인이 신청 #10003(version 1)을 승인한다. 프로그램은 트랜잭션 안에서 신청 행을 `SELECT … FOR UPDATE`로 잠그고(QRY-08), 상태·version을 확인한 뒤 APPROVED로 바꾸고 승인자를 기록하며(QRY-10, 이때 `EXCLUDE` 제약이 시간 충돌을 검사), 이력을 남긴다(QRY-06).
5. 작업 당일 박신청이 작업 시작을 누르면 상태가 IN_PROGRESS로 바뀌고 이력이 추가된다. (QRY-08, QRY-09, QRY-06)
6. 작업이 끝나면 박신청이 실제 시작·종료 시각과 결과(SUCCESS)를 입력한다. 프로그램은 하나의 트랜잭션에서 `change_result`에 결과를 추가하고(QRY-11), 상태를 COMPLETED로 바꾸고(QRY-09), 이력을 남긴다(QRY-06).
7. 누구든 신청 상세 화면에서 신청 정보, 결과, 처리 이력 전체를 확인할 수 있다. (QRY-18, QRY-19)

**실행 예시**

```bash
$ python -m changegate.cli --user park_req request 2 "웹서버 OpenSSL 보안 패치" PATCH MEDIUM \
      "2026-12-03 01:00" "2026-12-03 02:00" --rollback "패키지 이전 버전으로 다운그레이드 후 재시작"
신청 완료: request_id=10003, 상태=PENDING, version=1

$ python -m changegate.cli --user kim_approver approve 10003 --version 1
승인 완료: request_id=10003

$ python -m changegate.cli --user park_req start 10003
작업 시작: request_id=10003, 상태=IN_PROGRESS

$ python -m changegate.cli --user park_req result 10003 SUCCESS "2026-12-03 01:05" "2026-12-03 01:40" \
      --note "패치 적용 및 서비스 정상 확인"
결과 기록 완료: request_id=10003, 결과=SUCCESS

$ python -m changegate.cli --user park_req show 10003
#10003 [COMPLETED] 웹서버 OpenSSL 보안 패치  (web-01)  version=4
  작업 시간: 2026-12-03 01:00 ~ 2026-12-03 02:00
  신청자: 박신청  승인자: 김승인
changed_at        from_status  to_status    changed_by_name  reason
2026-11-24 10:51               PENDING      박신청            신청 등록
2026-11-24 10:52  PENDING      APPROVED     김승인            승인
2026-11-24 10:52  APPROVED     IN_PROGRESS  박신청            작업 시작
2026-11-24 10:52  IN_PROGRESS  COMPLETED    박신청            작업 결과 기록
```

**결과**: `change_request` 1행 추가(최종 상태 COMPLETED, version 4, approver_id = 김승인), `change_status_history` 4행 추가, `change_result` 1행 추가(outcome = SUCCESS).

### SC-02. 겹치는 작업을 두 승인자가 동시에 승인 (예외 — 동시 갱신)

- **사용자**: 승인자 김승인(`kim_approver`), 승인자 이승인(`lee_approver`)
- **상황**: 코어 스위치 `core-sw-01`에 대해 박신청의 펌웨어 업그레이드(#1, 내일 02:00~04:00)와 최신청의 VLAN 추가(#2, 내일 03:00~05:00)가 각각 대기 중이다. 두 작업은 03:00~04:00이 겹친다. 두 승인자가 서로의 결정을 모른 채 거의 동시에 승인 버튼을 누른다.
- **기대 동작**: 먼저 커밋한 승인 한 건만 성공한다. 나중 승인은 먼저 승인한 트랜잭션이 끝날 때까지 기다린 뒤 `EXCLUDE` 제약 위반(SQLSTATE 23P01)으로 실패하고, 트랜잭션 전체가 롤백된다. 프로그램은 어떤 작업과 겹치는지 알려 준다.

**진행 흐름**

1. 김승인이 #1을 승인한다. 트랜잭션 A가 #1 행을 잠그고(QRY-08) APPROVED로 바꾼다(QRY-10). 이 순간 `ex_change_request_no_overlap` 인덱스에 #1의 작업 시간이 들어간다. A는 아직 커밋 전이다.
2. 이승인이 #2를 승인한다. 트랜잭션 B는 #2 행을 잠그고(QRY-08) APPROVED로 바꾸려 한다(QRY-10). `EXCLUDE` 제약 검사에서 커밋되지 않은 #1과 시간이 겹치는 것을 발견하고, A가 끝날 때까지 **대기**한다.
3. A가 이력을 남기고(QRY-06) 커밋한다.
4. B의 제약 검사가 다시 진행되어 위반(23P01)이 확정되고, B는 롤백된다. 프로그램은 겹치는 작업을 조회해(QRY-14) 이승인에게 안내한다.
5. 이승인은 장비별 일정표(QRY-13)를 보고 #2를 반려하거나, 최신청에게 시간을 바꿔 다시 신청하라고 요청한다.

**실행 예시** (터미널 두 개. A가 커밋 전에 머무르도록 시연용 대기 지점 `CG_PAUSE_POINT`를 켠다)

```bash
# 터미널 1 — 김승인: UPDATE 후 커밋 전에 3초 대기
$ CG_PAUSE_POINT=approve_after_update:3 python -m changegate.cli --user kim_approver approve 1 --version 1
[pause-point] approve_after_update: 트랜잭션을 연 채로 3초 대기합니다.
승인 완료: request_id=1

# 터미널 2 — 이승인: 터미널 1이 대기하는 동안 실행 → 터미널 1이 커밋할 때까지 멈춰 있다가 실패
$ python -m changegate.cli --user lee_approver approve 2 --version 1
오류: 같은 장비에 이미 승인된 작업과 시간이 겹칩니다: #1 11-25 02:00~04:00

$ psql -d changegate -c "SELECT request_id, status, approver_id, version FROM change_request WHERE request_id IN (1, 2);"
 request_id |  status  | approver_id | version
------------+----------+-------------+---------
          1 | APPROVED |           2 |       2
          2 | PENDING  |             |       1
```

**결과**: #1만 APPROVED(version 2), #2는 PENDING·version 1 그대로이고 #2의 승인 이력도 남지 않는다. 확정된 일정에 겹침이 없다. 같은 경쟁을 대기 지점 없이 20회 반복해도 매번 한 건만 승인된다(TEST-03).

### SC-03. 같은 신청을 두 화면에서 동시에 수정 (예외 — 갱신 손실)

- **사용자**: 신청자 박신청(`park_req`) — 노트북과 사무실 PC에서 같은 신청 #1을 열어 둔 상태
- **상황**: 두 화면 모두 version 1을 보고 있다. 노트북에서 작업 시간을 06:00~08:00으로 고쳐 저장한 뒤, 오래 열어 둔 PC 화면에서 09:00~10:00으로 고쳐 저장한다.
- **기대 동작**: 두 번째 저장이 첫 번째 수정을 덮어쓰지 않는다(갱신 손실 방지). 두 번째 저장은 "다른 사용자가 먼저 수정" 오류로 거부되고, 사용자는 최신 내용을 다시 불러온다.

**진행 흐름**

1. 노트북 화면이 `UPDATE … WHERE request_id = 1 AND version = 1`을 실행한다(QRY-07). 1행이 바뀌고 version이 2가 된다.
2. PC 화면도 같은 조건(version = 1)으로 `UPDATE`를 실행한다. 이미 version이 2이므로 바뀐 행이 0건이다.
3. 프로그램은 0건을 감지하고 `StaleVersion` 오류를 띄운다. 트랜잭션은 아무것도 바꾸지 않고 끝난다.
4. 승인 화면도 같은 원리로, 승인자가 본 version과 현재 version이 다르면 승인을 거부한다(SC-01의 QRY-08 단계). 승인자가 바뀌기 전 내용을 보고 승인하는 일을 막기 위해서이다.

**실행 예시**

```bash
$ python -m changegate.cli --user park_req edit 1 --version 1 --start "2026-11-25 06:00" --end "2026-11-25 08:00"
수정 완료: request_id=1, version=2

$ python -m changegate.cli --user park_req edit 1 --version 1 --start "2026-11-25 09:00" --end "2026-11-25 10:00"
오류: 다른 사용자가 먼저 수정했거나, 이미 처리된 신청입니다. 새로 고친 뒤 다시 시도하세요.
```

**결과**: #1의 작업 시간은 첫 번째 수정(06:00~08:00), version은 2. 나중 저장은 반영되지 않았고 사용자에게 다시 시도하라고 안내했다.

### SC-04. 승인 처리 중 프로그램 중단과 잘못된 입력 (예외 — 실행 중 중단, 제약조건 위반)

- **사용자**: 승인자 김승인(`kim_approver`), 신청자 박신청(`park_req`)
- **상황**
  - (a) 김승인이 #1을 승인하는 도중, 상태를 APPROVED로 바꾼 직후 이력을 저장하기 전에 프로그램이 강제 종료된다(Ctrl+C, 연결 끊김, 서버 장애 등).
  - (b) 박신청이 종료 시각이 시작보다 이른 신청이나, 허용되지 않는 위험도 값(URGENT)을 입력한다.
- **기대 동작**
  - (a) 커밋되지 않은 트랜잭션은 PostgreSQL이 자동으로 롤백한다. 상태만 APPROVED로 바뀌고 이력은 없는 "반쯤 반영된" 데이터가 남지 않는다.
  - (b) 응용 프로그램 검사나 DB `CHECK` 제약이 입력을 거부하고, 행은 하나도 추가되지 않는다.

**진행 흐름**

1. (a) 시연용 실패 지점 `CG_FAIL_POINT=approve_after_update`를 켜고 승인한다. QRY-08, QRY-10까지 실행된 뒤 프로세스가 `os._exit`로 즉시 종료된다(종료 코드 137).
2. (a) 연결이 끊기면 PostgreSQL 서버가 열려 있던 트랜잭션을 롤백하고 행 잠금을 푼다.
3. (a) `psql`로 확인하면 #1은 PENDING·approver_id 없음·version 1이고, 이력은 "신청 등록" 1건뿐이다. 다시 승인하면 정상 처리된다.
4. (b) 종료 ≤ 시작이면 응용 프로그램이 DB에 보내기 전에 거부한다. 위험도 URGENT는 `change_request_risk_level_check` 제약이 거부하고, 트랜잭션이 롤백된다.

**실행 예시**

```bash
# (a) 승인 도중 강제 종료
$ CG_FAIL_POINT=approve_after_update python -m changegate.cli --user kim_approver approve 1 --version 1
[fail-point] approve_after_update: 트랜잭션 도중 프로세스를 강제 종료합니다.
$ echo $?
137
$ psql -d changegate -c "SELECT request_id, status, approver_id, version FROM change_request WHERE request_id = 1;"
 request_id | status  | approver_id | version
------------+---------+-------------+---------
          1 | PENDING |             |       1
$ psql -d changegate -c "SELECT count(*) FROM change_status_history WHERE request_id = 1;"
 count
-------
     1

# (b) 잘못된 입력
$ python -m changegate.cli --user park_req request 2 "설정 변경" CONFIG LOW "2026-12-05 04:00" "2026-12-05 03:00" --rollback "원복"
오류: 작업 종료 시각은 시작 시각보다 늦어야 합니다.
$ python -m changegate.cli --user park_req request 2 "설정 변경" CONFIG URGENT "2026-12-05 03:00" "2026-12-05 04:00" --rollback "원복"
오류: 입력값이 업무 규칙에 맞지 않습니다. (change_request_risk_level_check)
```

**결과**: (a) `change_request`와 `change_status_history`는 승인 시도 전과 똑같고, 남아 있는 트랜잭션이나 잠금도 없다. (b) `change_request` 행 수 변화 없음.

## 4. 시스템 구조

### 4.1 구성 요소

```
                         ┌──────────────────────────── 응용 프로그램 (Python 3.12) ───────────────────────────┐
[신청자·승인자·관리자] ──▶ │  웹 화면 (Flask)  ─┐                                                             │
   브라우저 / 터미널   ──▶ │  명령줄 도구 (CLI) ─┴─▶ 서비스 계층 services.py ──psycopg 3 (매개변수화 SQL)──▶ │──▶ [PostgreSQL 16]
                         │                       · 권한 검사 · 입력 검증 · 트랜잭션 경계                       │      DB: changegate
                         │                       · 오류 시 ROLLBACK 후 사용자 메시지                           │      확장: btree_gist
                         │                       · 교착 상태(40P01) 시 최대 3회 재시도                         │
                         └──────────────────────────────────────────────────────────────────────────────────┘
```

| 구성 요소 | 역할 | 사용 기술 |
|---|---|---|
| 웹 화면 | 로그인, 신청·승인·검색·일정표·통계 화면 | Python 3.12, Flask 3 |
| 명령줄 도구 (CLI) | 같은 기능을 터미널에서 실행. 동시성·중단 시연과 자동 테스트에 사용 | Python argparse (`python -m changegate.cli`) |
| 서비스 계층 | 함수(FUNC-01~16) 구현. 권한·입력 검사, 트랜잭션 범위 설정, 예외를 사용자 메시지로 변환 | Python, psycopg 3 (`%s` 자리표시자 → 서버 측 매개변수 바인딩) |
| 비밀번호 처리 | 비밀번호를 해시로만 저장하고 검증 | Werkzeug `generate_password_hash` / `check_password_hash` (PBKDF2-SHA256) |
| DBMS | 데이터 저장, 제약조건(PK·FK·UNIQUE·CHECK·EXCLUDE), 행 잠금, 트랜잭션 | PostgreSQL 16, `btree_gist` 확장 |

### 4.2 테이블 구성

| 테이블 | 설명 | 기본키 | 외래키 | 주요 제약조건 (UNIQUE, CHECK, NOT NULL) |
|---|---|---|---|---|
| `department` | 부서 | `dept_id` | — | `UNIQUE (dept_name)` |
| `app_user` | 사용자와 역할 | `user_id` | `dept_id` → `department` | `UNIQUE (login_id)`, `CHECK (role IN ('REQUESTER','APPROVER','ADMIN'))`, `CHECK (login_id ~ '^[a-z0-9_]{4,30}$')` |
| `device` | 변경 대상 장비 | `device_id` | `dept_id` → `department` | `UNIQUE (hostname)`, `UNIQUE (mgmt_ip)`, `CHECK (device_type IN (…))`, `CHECK (status IN ('ACTIVE','RETIRED'))`, IPv4 단일 주소 검사 |
| `change_request` | 변경 작업 신청 (핵심) | `request_id` | `device_id` → `device`, `requester_id` → `app_user`, `approver_id` → `app_user` (NULL 허용) | **`EXCLUDE USING gist (device_id WITH =, planned_period WITH &&) WHERE (status IN ('APPROVED','IN_PROGRESS','COMPLETED','FAILED','ROLLED_BACK'))`**, `CHECK (approver_id <> requester_id)`, 작업 시간 `[시작, 종료)`·24시간 이내, 상태별 승인자 필수 여부, `CHECK (version >= 1)`, `rollback_plan NOT NULL` |
| `change_status_history` | 상태 변경 이력 (감사 기록) | `history_id` | `request_id` → `change_request`, `changed_by` → `app_user` | `CHECK (from_status IS DISTINCT FROM to_status)` |
| `change_result` | 작업 수행 결과 (신청당 0~1건) | `request_id` | `request_id` → `change_request`, `recorded_by` → `app_user` | `CHECK (outcome IN ('SUCCESS','FAILED','ROLLED_BACK'))`, `CHECK (actual_end > actual_start)` |

- 정규화 수준: **3NF**. 모든 일반 속성은 해당 테이블의 기본키에만 함수적으로 종속된다.
  - 부서명은 `department`로 분리해 `app_user`·`device`에서 부서명이 중복 저장되지 않게 했다. `dept_id → dept_name` 이행 종속을 제거한 것이다.
  - 장비 정보(호스트명, IP)는 `device`에만 두고 `change_request`는 `device_id`만 참조한다.
  - 상태 이력은 신청 1건에 여러 행이 생기는 반복 그룹이므로 `change_status_history`로 분리했다.
  - 작업 결과는 완료된 신청에만 존재하므로 `change_result`(1:0..1)로 분리해 `change_request`에 NULL 컬럼이 늘어나지 않게 했다.
  - `planned_period`(`tstzrange`)는 PostgreSQL의 단일 스칼라 값(시작·종료를 가진 하나의 구간)으로 취급하며, 겹침 검사(`&&`)를 하나의 제약조건으로 표현하기 위해 시작·종료 두 컬럼 대신 사용했다.
  - 반정규화는 하지 않았다.

### 4.3 트랜잭션·동시성 처리

모든 트랜잭션은 PostgreSQL 기본 격리 수준인 **READ COMMITTED**를 사용하고, 응용 프로그램은 자동 커밋을 끈 명시적 트랜잭션 블록(`with conn.transaction():`)으로 범위를 정한다. 블록 안에서 예외가 나면 블록 전체가 롤백된다.

| 작업 | 트랜잭션 범위 (포함되는 질의 ID) | 격리 수준 · 잠금 방식 | 사용 이유 |
|---|---|---|---|
| 변경 신청 등록 | QRY-04 → QRY-05 → QRY-06 | READ COMMITTED + 장비 행 `FOR SHARE` | 신청 행과 "신청 등록" 이력을 함께 저장한다. 같은 순간 장비가 폐기(RETIRED)되는 것을 막는다. |
| 신청 수정 | QRY-07 | READ COMMITTED + **낙관적 잠금** (`WHERE version = ?`, `version = version + 1`) | 사용자가 화면을 오래 열어 두는 작업이라 행을 잠가 둘 수 없다. 나중 저장이 앞선 수정을 덮어쓰는 갱신 손실을 막는다 (SC-03). |
| 승인 | QRY-08 → QRY-10 → QRY-06 (실패 시 QRY-14로 충돌 작업 조회) | READ COMMITTED + 신청 행 `SELECT … FOR UPDATE` + version 확인 + **`EXCLUDE` 제약** | 상태 전이와 이력이 함께 반영되어야 한다. 같은 신청에 대한 동시 처리는 행 잠금으로 직렬화하고, 서로 다른 신청 간 시간 겹침은 `EXCLUDE` 제약이 DB 차원에서 막는다 (SC-02). |
| 반려 | QRY-08 → QRY-10 → QRY-06 | READ COMMITTED + `FOR UPDATE` + version 확인 | 같은 신청을 한 사람은 승인, 다른 사람은 반려하는 경쟁을 막는다. |
| 신청 취소 | QRY-08 → QRY-09 → QRY-06 | READ COMMITTED + `FOR UPDATE` | 승인과 취소가 동시에 일어나도 한쪽만 반영된다. |
| 작업 시작 | QRY-08 → QRY-09 → QRY-06 | READ COMMITTED + `FOR UPDATE` | APPROVED 상태에서만 시작할 수 있도록 상태 확인과 변경을 원자적으로 처리한다. |
| 작업 결과 기록 | QRY-08 → QRY-11 → QRY-09 → QRY-06 | READ COMMITTED + `FOR UPDATE` | 결과·상태·이력 중 하나라도 실패하면 모두 롤백해 셋이 어긋나지 않게 한다 (TEST-09). |

- **격리 수준 선택 이유**: 업무 규칙은 행 잠금(`FOR UPDATE`)과 DB 제약조건(`EXCLUDE`, `CHECK`)이 보장하므로, READ COMMITTED로도 이상 현상이 생기지 않는다. SERIALIZABLE은 정확성 이득 없이 직렬화 실패와 재시도만 늘린다.
- **교착 상태 처리**:
  - 각 트랜잭션은 신청 행 하나만 잠그므로, 잠금 순서가 엇갈려 생기는 교착 상태는 구조적으로 거의 발생하지 않는다.
  - 다만 겹치는 두 승인이 `EXCLUDE` 인덱스에 동시에 들어가면 서로를 기다리는 상황이 드물게 생길 수 있다. 이때 PostgreSQL이 한쪽을 `deadlock_detected`(40P01)로 취소하면, 서비스 계층이 잠시 후 최대 3회 다시 실행한다. 재실행에서는 상대가 이미 커밋했으므로 정상적으로 충돌 오류로 끝난다.
  - 잠금 대기가 길어지지 않도록 세션마다 `lock_timeout = 5s`를 설정한다.
- **실패 시 롤백**: 제약 위반, 권한 오류, 프로그램 중단 등 어떤 이유로든 커밋 전에 실패하면 트랜잭션 전체가 롤백된다. 프로세스가 죽거나 연결이 끊긴 경우에는 PostgreSQL 서버가 자동으로 롤백하고 잠금을 해제한다 (SC-04).

### 4.4 인덱스

| 인덱스 | 테이블(컬럼) | 사용하는 질의 ID | 이유 |
|---|---|---|---|
| `ex_change_request_no_overlap` (GiST, 부분 인덱스. `EXCLUDE` 제약이 생성) | `change_request(device_id, planned_period) WHERE status IN (확정 상태)` | QRY-10(제약 검사), QRY-13, QRY-14, QRY-15 | 시간 겹침 제약을 검사하는 인덱스이자, "특정 장비의 특정 기간 확정 일정" 조회에 그대로 쓰인다. 10,002건 기준 장비별 일정 조회(QRY-13)가 순차 탐색 1.92 ms → 인덱스 0.61 ms (읽는 행 10,002 → 38). |
| `idx_change_request_period` (GiST) | `change_request(planned_period)` | QRY-12, QRY-16 | 장비를 지정하지 않은 기간 검색·월별 통계에서 구간 겹침(`&&`) 조건으로 해당 기간 신청만 읽는다. |
| `idx_change_request_status_created` (B-tree) | `change_request(status, created_at DESC)` | QRY-12, QRY-15 | 상태별 목록(예: PENDING 984건)을 최신순으로 정렬해 페이지 단위로 읽는다. |
| `idx_status_history_request` (B-tree) | `change_status_history(request_id, changed_at)` | QRY-19 | 이력 3만 4천여 건 중 신청 한 건의 이력만 시간순으로 읽는다. |
| `idx_change_result_actual_start` (B-tree) | `change_result(actual_start)` | QRY-17 | 기간별 작업 성공률 통계에서 해당 기간 결과만 읽는다. |

- **EXPLAIN에서 발견한 문제**: psycopg는 작은 Python 정수를 `smallint`로 보내기 때문에, `device_id = %s`로 쓰면 `integer` 컬럼과 타입이 달라 GiST 인덱스가 `device_id` 조건을 쓰지 못하고 기간 조건만으로 1,825행을 읽었다. 질의에 `%s::integer`로 형변환을 명시해 인덱스 조건 `(device_id = 10) AND (planned_period && …)`이 적용되도록 수정했다 (TEST-10).

### 4.5 실행 환경과 초기화 절차

- PostgreSQL 버전: 16 (`btree_gist` 확장 사용. PostgreSQL 기본 contrib 모듈에 포함)
- 응용 프로그램: Python 3.12 이상, `pip install "psycopg[binary]" flask werkzeug`
- DB 생성: `createdb changegate`
- 스키마 생성: `psql -d changegate -f schema.sql` (테이블 6개, 제약조건, 인덱스. 다시 실행하면 초기화됨)
- 초기 데이터 입력: `psql -d changegate -f seed.sql`
  - 부서 4, 사용자 8, 장비 51, 변경 신청 10,002건(시연용 겹치는 신청 #1·#2 포함), 이력 약 34,000건, 결과 약 7,700건
  - 날짜는 실행 시점 기준으로 생성되므로 언제 실행해도 과거 이력과 앞으로의 일정이 함께 만들어진다.
  - 모든 계정의 비밀번호: `changegate123`
- 접속 정보: 환경변수 `CG_DSN` (예: `export CG_DSN="dbname=changegate user=postgres"`). 비밀번호 등 비밀값은 소스에 넣지 않는다.
- 프로그램 실행
  - 웹: `flask --app changegate.web run`
  - CLI: `python -m changegate.cli --user <아이디> <명령> …`
- 자동 테스트: `python tests/run_tests.py` (매 테스트 전 스키마·초기 데이터 재생성 후 TEST-01~10 실행)

| 시연 계정 | 역할 | 부서 |
|---|---|---|
| `admin` | ADMIN | 인프라운영팀 |
| `kim_approver`, `lee_approver`, `yoon_approver` | APPROVER | 인프라운영팀, 네트워크팀, 정보보안팀 |
| `park_req`, `choi_req`, `jung_req`, `han_req` | REQUESTER | 인프라운영팀, 네트워크팀, 정보보안팀, 서비스개발팀 |

## 5. UML 다이어그램

### 5.1 유스케이스 다이어그램

```plantuml
@startuml
left to right direction
skinparam actorStyle awesome
skinparam packageStyle rectangle
skinparam defaultFontName "Noto Sans CJK KR"

actor "신청자\n(REQUESTER)" as REQ
actor "승인자\n(APPROVER)" as APV
actor "관리자\n(ADMIN)" as ADM
ADM -|> APV

rectangle "ChangeGate 시스템" {
  usecase "로그인" as UC01
  usecase "장비 목록 조회" as UC02
  usecase "장비 등록" as UC03
  usecase "변경 작업 신청" as UC04
  usecase "신청 수정·취소" as UC05
  usecase "작업 시작" as UC10
  usecase "작업 결과 기록" as UC11
  usecase "신청 검색" as UC12
  usecase "장비별 일정표 조회" as UC13
  usecase "신청 상세·이력 조회" as UC15
  usecase "승인 대기 목록 조회" as UC06
  usecase "변경 작업 승인" as UC07
  usecase "변경 작업 반려" as UC08
  usecase "충돌 작업 확인" as UC09
  usecase "작업 통계 조회" as UC14
}

REQ --> UC01
REQ --> UC02
REQ --> UC04
REQ --> UC05
REQ --> UC10
REQ --> UC11
REQ --> UC12
REQ --> UC13
REQ --> UC15

UC01 <-- APV
UC02 <-- APV
UC12 <-- APV
UC13 <-- APV
UC15 <-- APV
UC06 <-- APV
UC07 <-- APV
UC08 <-- APV
UC14 <-- APV
UC03 <-- ADM

UC04 ..> UC02 : <<include>>
UC07 ..> UC09 : <<include>>
@enduml
```

> 관리자는 승인자를 상속(일반화)하므로 승인자의 모든 유스케이스를 수행할 수 있고, 추가로 장비 등록을 담당한다. 신청 시 대상 장비를 고르기 위해 장비 목록 조회를 포함하고, 승인 시 시간 충돌이 나면 충돌 작업 확인을 포함한다(include).

### 5.2 시퀀스 다이어그램 — SC-01 변경 작업 승인 (정상)

```mermaid
sequenceDiagram
    autonumber
    actor A as 승인자 김승인
    participant App as 응용 프로그램<br/>(services.py)
    participant DB as PostgreSQL

    A->>App: 신청 10003 승인 (본 version = 1)
    App->>App: 역할 확인 (APPROVER)
    App->>DB: BEGIN (READ COMMITTED)
    App->>DB: QRY-08 SELECT … FROM change_request WHERE request_id = 10003 FOR UPDATE
    DB-->>App: status = PENDING, version = 1, requester_id = 4 (행 잠금 획득)
    App->>App: 상태·version·본인 신청 여부 확인
    App->>DB: QRY-10 UPDATE change_request SET status = 'APPROVED', approver_id = 2, version = version + 1
    Note over DB: EXCLUDE 제약 검사<br/>web-01, 12-03 01:00~02:00과 겹치는 확정 작업 없음
    DB-->>App: UPDATE 1
    App->>DB: QRY-06 INSERT INTO change_status_history (PENDING → APPROVED)
    App->>DB: COMMIT
    DB-->>App: 커밋 완료 (행 잠금 해제)
    App-->>A: 승인 완료: request_id=10003
```

### 5.3 시퀀스 다이어그램 — SC-02 겹치는 작업 동시 승인 (예외)

```mermaid
sequenceDiagram
    autonumber
    actor K as 승인자 김승인
    actor L as 승인자 이승인
    participant TA as 응용 프로그램<br/>트랜잭션 A
    participant TB as 응용 프로그램<br/>트랜잭션 B
    participant DB as PostgreSQL

    K->>TA: 신청 1 승인 (core-sw-01, 02:00~04:00)
    TA->>DB: BEGIN, QRY-08 SELECT … WHERE request_id = 1 FOR UPDATE
    TA->>DB: QRY-10 UPDATE … SET status = 'APPROVED' WHERE request_id = 1
    Note over DB: 신청 1 작업 시간이 EXCLUDE 인덱스에 들어감 (A 미커밋)
    L->>TB: 신청 2 승인 (core-sw-01, 03:00~05:00)
    TB->>DB: BEGIN, QRY-08 SELECT … WHERE request_id = 2 FOR UPDATE
    TB->>DB: QRY-10 UPDATE … SET status = 'APPROVED' WHERE request_id = 2
    Note over DB: 미커밋 신청 1과 겹침 발견 → B는 A가 끝날 때까지 대기
    TA->>DB: QRY-06 INSERT 이력, COMMIT
    DB-->>TA: 커밋 완료
    TA-->>K: 승인 완료: request_id=1
    DB-->>TB: ERROR 23P01 exclusion_violation (ex_change_request_no_overlap)
    TB->>DB: ROLLBACK (신청 2는 PENDING, version 1 그대로)
    TB->>DB: QRY-14 겹치는 확정 작업 조회
    DB-->>TB: 신청 1 02:00~04:00
    TB-->>L: 오류: 같은 장비에 이미 승인된 작업과 시간이 겹칩니다: 신청 1 …
```

### 5.4 시퀀스 다이어그램 — SC-04 승인 도중 프로그램 중단 (예외)

```mermaid
sequenceDiagram
    autonumber
    actor K as 승인자 김승인
    participant App as 응용 프로그램
    participant DB as PostgreSQL

    K->>App: 신청 1 승인
    App->>DB: BEGIN, QRY-08 SELECT … FOR UPDATE
    App->>DB: QRY-10 UPDATE … SET status = 'APPROVED'
    DB-->>App: UPDATE 1 (미커밋)
    Note over App: 프로세스 강제 종료 (Ctrl+C·장애)<br/>QRY-06 이력 저장과 COMMIT 미실행
    App--xDB: 연결 끊김
    DB->>DB: 열린 트랜잭션 자동 ROLLBACK, 행 잠금 해제
    K->>DB: SELECT status, version FROM change_request WHERE request_id = 1
    DB-->>K: PENDING, version 1 (변경 없음), 이력 1건
```

## 6. 역할 분담

| 팀원 | 담당 |
|---|---|
| 양지우 | 1인 팀 — 요구사항 분석, ERD·스키마 설계(REQ-01~13), 서비스·질의 구현(FEAT-01~15, FUNC-01~16, QRY-01~19), 웹·CLI 개발, 테스트(TEST-01~10)와 시연 준비 |

## 7. 기타 메모

- **시연용 환경변수** (운영 기능이 아니라 예외 상황 재현용이며, 설정하지 않으면 아무 동작도 하지 않는다)
  - `CG_PAUSE_POINT=approve_after_update:초`: 승인 UPDATE 직후 트랜잭션을 연 채로 지정한 초만큼 대기 → 동시 승인 재현 (SC-02)
  - `CG_FAIL_POINT=approve_after_update`: 같은 지점에서 프로세스를 즉시 종료 → 실행 중 중단 재현 (SC-04)
- **SQL 인젝션 방지**: 모든 값은 `%s` 자리표시자로 전달한다. 자리표시자로 넘길 수 없는 정렬 컬럼(`ORDER BY`)은 정해진 목록(start, created, risk, status)에서만 고른다 (TEST-08).
- **상태 전이**
  - `PENDING → APPROVED / REJECTED / CANCELLED`
  - `APPROVED → IN_PROGRESS / CANCELLED`
  - `IN_PROGRESS → COMPLETED / FAILED / ROLLED_BACK`
  - 그 밖의 전이는 서비스 계층이 거부한다.
- 확정 상태(APPROVED, IN_PROGRESS, COMPLETED, FAILED, ROLLED_BACK)의 작업만 시간 겹침 검사 대상이다. 대기(PENDING) 중인 신청끼리는 시간이 겹쳐도 되며, 승인 시점에 하나만 확정된다.
