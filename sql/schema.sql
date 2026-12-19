-- ChangeGate schema (PostgreSQL 16)
-- 실행: psql -d changegate -f schema.sql

DROP TABLE IF EXISTS change_result, change_status_history, change_request,
                     device, app_user, department CASCADE;

-- 범위 타입(tstzrange)과 정수 컬럼을 하나의 GiST 인덱스·EXCLUDE 제약에 함께 쓰기 위해 필요
CREATE EXTENSION IF NOT EXISTS btree_gist;

-- 1. 부서
CREATE TABLE department (
    dept_id     integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    dept_name   varchar(50) NOT NULL UNIQUE
);

-- 2. 사용자 (신청자 / 승인자 / 관리자)
CREATE TABLE app_user (
    user_id       integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    login_id      varchar(30)  NOT NULL UNIQUE,
    password_hash varchar(255) NOT NULL,
    user_name     varchar(50)  NOT NULL,
    role          varchar(10)  NOT NULL
                  CHECK (role IN ('REQUESTER', 'APPROVER', 'ADMIN')),
    dept_id       integer      NOT NULL REFERENCES department (dept_id),
    is_active     boolean      NOT NULL DEFAULT true,
    created_at    timestamptz  NOT NULL DEFAULT now(),
    CHECK (login_id ~ '^[a-z0-9_]{4,30}$')
);

-- 3. 대상 장비
CREATE TABLE device (
    device_id   integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    hostname    varchar(63) NOT NULL UNIQUE,
    device_type varchar(10) NOT NULL
                CHECK (device_type IN ('SERVER', 'SWITCH', 'ROUTER', 'FIREWALL', 'STORAGE')),
    mgmt_ip     inet        NOT NULL UNIQUE,
    location    varchar(50),
    dept_id     integer     NOT NULL REFERENCES department (dept_id),
    status      varchar(10) NOT NULL DEFAULT 'ACTIVE'
                CHECK (status IN ('ACTIVE', 'RETIRED')),
    created_at  timestamptz NOT NULL DEFAULT now(),
    CHECK (hostname ~ '^[A-Za-z0-9][A-Za-z0-9-]*$'),
    CHECK (family(mgmt_ip) = 4 AND masklen(mgmt_ip) = 32)
);

-- 4. 변경 작업 신청
CREATE TABLE change_request (
    request_id     integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    device_id      integer      NOT NULL REFERENCES device (device_id),
    requester_id   integer      NOT NULL REFERENCES app_user (user_id),
    approver_id    integer               REFERENCES app_user (user_id),
    title          varchar(100) NOT NULL CHECK (length(trim(title)) > 0),
    change_type    varchar(12)  NOT NULL
                   CHECK (change_type IN ('MAINTENANCE', 'PATCH', 'CONFIG', 'DEPLOY')),
    risk_level     varchar(10)  NOT NULL CHECK (risk_level IN ('LOW', 'MEDIUM', 'HIGH')),
    description    text,
    rollback_plan  text         NOT NULL CHECK (length(trim(rollback_plan)) > 0),
    planned_period tstzrange    NOT NULL,
    status         varchar(12)  NOT NULL DEFAULT 'PENDING'
                   CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED', 'CANCELLED',
                                     'IN_PROGRESS', 'COMPLETED', 'FAILED', 'ROLLED_BACK')),
    decided_at     timestamptz,
    version        integer      NOT NULL DEFAULT 1 CHECK (version >= 1),
    created_at     timestamptz  NOT NULL DEFAULT now(),
    updated_at     timestamptz  NOT NULL DEFAULT now(),

    -- 작업 시간: [시작, 종료) 형태, 시작 < 종료, 최대 24시간
    CHECK (NOT isempty(planned_period)
           AND lower_inc(planned_period) AND NOT upper_inc(planned_period)
           AND NOT lower_inf(planned_period) AND NOT upper_inf(planned_period)
           AND upper(planned_period) - lower(planned_period) <= interval '24 hours'),
    -- 자기 신청은 승인할 수 없음
    CHECK (approver_id IS NULL OR approver_id <> requester_id),
    -- 대기 중이면 승인자 없음, 승인·반려 이후 상태이면 승인자와 결정 시각 필수
    CHECK (status <> 'PENDING' OR (approver_id IS NULL AND decided_at IS NULL)),
    CHECK (status IN ('PENDING', 'CANCELLED')
           OR (approver_id IS NOT NULL AND decided_at IS NOT NULL)),

    -- 핵심 업무 규칙: 같은 장비에 확정된 작업 시간은 겹칠 수 없다
    CONSTRAINT ex_change_request_no_overlap
        EXCLUDE USING gist (device_id WITH =, planned_period WITH &&)
        WHERE (status IN ('APPROVED', 'IN_PROGRESS', 'COMPLETED', 'FAILED', 'ROLLED_BACK'))
);

-- 5. 상태 변경 이력 (감사 기록)
CREATE TABLE change_status_history (
    history_id  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    request_id  integer     NOT NULL REFERENCES change_request (request_id),
    from_status varchar(12),
    to_status   varchar(12) NOT NULL,
    changed_by  integer     NOT NULL REFERENCES app_user (user_id),
    changed_at  timestamptz NOT NULL DEFAULT now(),
    reason      varchar(500),
    CHECK (from_status IS DISTINCT FROM to_status)
);

-- 6. 작업 수행 결과 (신청 1건당 최대 1건)
CREATE TABLE change_result (
    request_id   integer     PRIMARY KEY REFERENCES change_request (request_id),
    outcome      varchar(12) NOT NULL CHECK (outcome IN ('SUCCESS', 'FAILED', 'ROLLED_BACK')),
    actual_start timestamptz NOT NULL,
    actual_end   timestamptz NOT NULL,
    result_note  text,
    recorded_by  integer     NOT NULL REFERENCES app_user (user_id),
    recorded_at  timestamptz NOT NULL DEFAULT now(),
    CHECK (actual_end > actual_start)
);

-- 인덱스 (PK·UNIQUE·EXCLUDE 제약이 자동으로 만드는 인덱스 외)
-- ex_change_request_no_overlap: EXCLUDE 제약이 만드는 GiST (device_id, planned_period) 부분 인덱스
CREATE INDEX idx_change_request_period         ON change_request USING gist (planned_period);
CREATE INDEX idx_change_request_status_created ON change_request (status, created_at DESC);
CREATE INDEX idx_status_history_request        ON change_status_history (request_id, changed_at);
CREATE INDEX idx_change_result_actual_start    ON change_result (actual_start);
