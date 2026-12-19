"""ChangeGate 서비스 계층.

함수 이름과 QRY_xx 상수는 명세서(ChangeGate_spec.xlsx)의 Function·Query 시트와 1:1로 대응한다.
모든 SQL은 %s / %(name)s 자리표시자로 값을 넘긴다 (Prepared Statement, SQL 인젝션 방지).
"""
import os
import time
from dataclasses import dataclass
from datetime import datetime

import psycopg
from psycopg import errors
from werkzeug.security import check_password_hash

from .db import (InvalidInput, InvalidState, NotFound, PermissionDenied,
                 ScheduleConflict, StaleVersion, with_deadlock_retry)

CONFIRMED = ("APPROVED", "IN_PROGRESS", "COMPLETED", "FAILED", "ROLLED_BACK")

# ---------------------------------------------------------------- 질의 (Query 시트)

QRY_01 = """
SELECT user_id, login_id, password_hash, user_name, role, dept_id, is_active
FROM app_user
WHERE login_id = %s"""

QRY_02 = """
INSERT INTO device (hostname, device_type, mgmt_ip, location, dept_id)
VALUES (%s, %s, %s, %s, %s)
RETURNING device_id"""

QRY_03 = """
SELECT d.device_id, d.hostname, d.device_type, host(d.mgmt_ip) AS mgmt_ip,
       d.location, dp.dept_name, d.status
FROM device d
JOIN department dp ON dp.dept_id = d.dept_id
WHERE (%(dept_id)s::integer IS NULL OR d.dept_id = %(dept_id)s::integer)
  AND (%(device_type)s::text IS NULL OR d.device_type = %(device_type)s)
ORDER BY d.hostname"""

QRY_04 = """
SELECT status
FROM device
WHERE device_id = %s
FOR SHARE"""

QRY_05 = """
INSERT INTO change_request (device_id, requester_id, title, change_type, risk_level,
                            description, rollback_plan, planned_period)
VALUES (%s, %s, %s, %s, %s, %s, %s, tstzrange(%s, %s, '[)'))
RETURNING request_id, version"""

QRY_06 = """
INSERT INTO change_status_history (request_id, from_status, to_status, changed_by, reason)
VALUES (%s, %s, %s, %s, %s)"""

QRY_07 = """
UPDATE change_request
SET title = %s, change_type = %s, risk_level = %s, description = %s,
    rollback_plan = %s, planned_period = tstzrange(%s, %s, '[)'),
    version = version + 1, updated_at = now()
WHERE request_id = %s AND requester_id = %s
  AND status = 'PENDING' AND version = %s
RETURNING version"""

QRY_08 = """
SELECT request_id, device_id, requester_id, status, version
FROM change_request
WHERE request_id = %s
FOR UPDATE"""

QRY_09 = """
UPDATE change_request
SET status = %s, version = version + 1, updated_at = now()
WHERE request_id = %s"""

QRY_10 = """
UPDATE change_request
SET status = %s, approver_id = %s, decided_at = now(),
    version = version + 1, updated_at = now()
WHERE request_id = %s"""

QRY_11 = """
INSERT INTO change_result (request_id, outcome, actual_start, actual_end, result_note, recorded_by)
VALUES (%s, %s, %s, %s, %s, %s)"""

# ORDER BY 컬럼은 자리표시자로 넘길 수 없으므로 SORT_COLUMNS 화이트리스트에서만 골라 끼워 넣는다.
QRY_12 = """
SELECT cr.request_id, cr.title, cr.change_type, cr.risk_level, cr.status,
       d.hostname, lower(cr.planned_period) AS start_at, upper(cr.planned_period) AS end_at,
       req.user_name AS requester_name, apv.user_name AS approver_name,
       count(*) OVER () AS total_count
FROM change_request cr
JOIN device d          ON d.device_id = cr.device_id
JOIN app_user req      ON req.user_id = cr.requester_id
LEFT JOIN app_user apv ON apv.user_id = cr.approver_id
WHERE (%(device_id)s::integer IS NULL OR cr.device_id = %(device_id)s::integer)
  AND (%(change_type)s::text IS NULL OR cr.change_type = %(change_type)s)
  AND (%(status)s::text      IS NULL OR cr.status = %(status)s)
  AND (%(risk_level)s::text  IS NULL OR cr.risk_level = %(risk_level)s)
  AND (%(keyword)s::text     IS NULL OR cr.title ILIKE '%%' || %(keyword)s || '%%')
  AND cr.planned_period && tstzrange(%(from_at)s, %(to_at)s, '[)')
ORDER BY {order_by}
LIMIT %(limit)s OFFSET %(offset)s"""

SORT_COLUMNS = {
    "start": "lower(cr.planned_period)",
    "created": "cr.created_at",
    "risk": "CASE cr.risk_level WHEN 'HIGH' THEN 1 WHEN 'MEDIUM' THEN 2 ELSE 3 END",
    "status": "cr.status",
}

QRY_13 = """
SELECT cr.request_id, cr.title, cr.status, cr.risk_level,
       lower(cr.planned_period) AS start_at, upper(cr.planned_period) AS end_at,
       u.user_name AS requester_name
FROM change_request cr
JOIN app_user u ON u.user_id = cr.requester_id
WHERE cr.device_id = %s::integer
  AND cr.planned_period && tstzrange(%s, %s, '[)')
  AND cr.status IN ('APPROVED', 'IN_PROGRESS', 'COMPLETED', 'FAILED', 'ROLLED_BACK')
ORDER BY lower(cr.planned_period)"""

QRY_14 = """
SELECT c.request_id, c.title, c.status,
       lower(c.planned_period) AS start_at, upper(c.planned_period) AS end_at
FROM change_request r
JOIN change_request c
  ON c.device_id = r.device_id
 AND c.planned_period && r.planned_period
 AND c.request_id <> r.request_id
WHERE r.request_id = %s
  AND c.status IN ('APPROVED', 'IN_PROGRESS', 'COMPLETED', 'FAILED', 'ROLLED_BACK')"""

QRY_15 = """
SELECT cr.request_id, cr.title, cr.risk_level, d.hostname,
       lower(cr.planned_period) AS start_at, upper(cr.planned_period) AS end_at,
       u.user_name AS requester_name, cr.version,
       EXISTS (SELECT 1
               FROM change_request c
               WHERE c.device_id = cr.device_id
                 AND c.planned_period && cr.planned_period
                 AND c.status IN ('APPROVED', 'IN_PROGRESS')) AS has_conflict
FROM change_request cr
JOIN device d   ON d.device_id = cr.device_id
JOIN app_user u ON u.user_id = cr.requester_id
WHERE cr.status = 'PENDING'
  AND cr.requester_id <> %s
ORDER BY lower(cr.planned_period)
LIMIT %s OFFSET %s"""

QRY_16 = """
SELECT date_trunc('month', lower(planned_period)) AS month,
       change_type,
       count(*) AS request_count,
       count(*) FILTER (WHERE status IN ('APPROVED', 'IN_PROGRESS', 'COMPLETED',
                                         'FAILED', 'ROLLED_BACK')) AS approved_count
FROM change_request
WHERE planned_period && tstzrange(%s, %s, '[)')
GROUP BY month, change_type
ORDER BY month, change_type"""

QRY_17 = """
WITH done AS (
    SELECT d.device_type, r.outcome
    FROM change_result r
    JOIN change_request c ON c.request_id = r.request_id
    JOIN device d         ON d.device_id = c.device_id
    WHERE r.actual_start >= %s AND r.actual_start < %s
)
SELECT device_type,
       count(*) AS total,
       count(*) FILTER (WHERE outcome = 'SUCCESS') AS success,
       round(100.0 * count(*) FILTER (WHERE outcome = 'SUCCESS') / count(*), 1) AS success_rate
FROM done
GROUP BY device_type
ORDER BY success_rate"""

QRY_18 = """
SELECT cr.*, lower(cr.planned_period) AS start_at, upper(cr.planned_period) AS end_at,
       d.hostname, d.device_type, req.user_name AS requester_name,
       apv.user_name AS approver_name,
       res.outcome, res.actual_start, res.actual_end, res.result_note
FROM change_request cr
JOIN device d               ON d.device_id = cr.device_id
JOIN app_user req           ON req.user_id = cr.requester_id
LEFT JOIN app_user apv      ON apv.user_id = cr.approver_id
LEFT JOIN change_result res ON res.request_id = cr.request_id
WHERE cr.request_id = %s"""

QRY_19 = """
SELECT h.history_id, h.from_status, h.to_status, h.changed_at, h.reason,
       u.user_name AS changed_by_name
FROM change_status_history h
JOIN app_user u ON u.user_id = h.changed_by
WHERE h.request_id = %s
ORDER BY h.changed_at, h.history_id"""

# ---------------------------------------------------------------- 함수 (Function 시트)


@dataclass
class User:
    user_id: int
    login_id: str
    user_name: str
    role: str
    dept_id: int


def _require_role(actor: User, *roles: str) -> None:
    if actor.role not in roles:
        raise PermissionDenied(f"권한 없음: {actor.role} 역할은 이 작업을 할 수 없습니다.")


def _validate_period(start: datetime, end: datetime) -> None:
    if start is None or end is None or start >= end:
        raise InvalidInput("작업 종료 시각은 시작 시각보다 늦어야 합니다.")
    if (end - start).total_seconds() > 24 * 3600:
        raise InvalidInput("작업 시간은 24시간을 넘을 수 없습니다.")


def _fail_point(name: str) -> None:
    """시연용 지점.
    CG_PAUSE_POINT=이름:초  → 그 지점에서 잠시 멈춘다(동시 요청 재현, 트랜잭션은 열린 상태).
    CG_FAIL_POINT=이름      → 그 지점에서 프로세스를 즉시 종료한다(실행 중 중단 재현)."""
    pause = os.environ.get("CG_PAUSE_POINT", "")
    if pause.startswith(name + ":"):
        secs = float(pause.split(":", 1)[1])
        print(f"[pause-point] {name}: 트랜잭션을 연 채로 {secs:g}초 대기합니다.", flush=True)
        time.sleep(secs)
    if os.environ.get("CG_FAIL_POINT") == name:
        print(f"[fail-point] {name}: 트랜잭션 도중 프로세스를 강제 종료합니다.", flush=True)
        os._exit(137)


def login(conn, login_id: str, password: str) -> User:                      # FUNC-01
    row = conn.execute(QRY_01, (login_id,)).fetchone()
    if row is None or not row["is_active"] or not check_password_hash(row["password_hash"], password):
        raise PermissionDenied("아이디 또는 비밀번호가 올바르지 않습니다.")
    return User(row["user_id"], row["login_id"], row["user_name"], row["role"], row["dept_id"])


def create_device(conn, actor: User, hostname: str, device_type: str,
                  mgmt_ip: str, location: str | None, dept_id: int) -> int:     # FUNC-02
    _require_role(actor, "ADMIN")
    try:
        with conn.transaction():
            return conn.execute(QRY_02, (hostname, device_type, mgmt_ip, location, dept_id)).fetchone()["device_id"]
    except errors.UniqueViolation as e:
        raise InvalidInput(f"이미 등록된 호스트명 또는 관리 IP입니다. ({e.diag.constraint_name})") from None
    except (errors.CheckViolation, errors.DataError) as e:
        raise InvalidInput(f"입력 형식이 올바르지 않습니다. ({e.diag.constraint_name or e.diag.message_primary})") from None
    except errors.ForeignKeyViolation:
        raise InvalidInput("존재하지 않는 부서입니다.") from None


def list_devices(conn, dept_id: int | None = None, device_type: str | None = None) -> list[dict]:  # FUNC-03
    return conn.execute(QRY_03, {"dept_id": dept_id, "device_type": device_type}).fetchall()


def create_change_request(conn, actor: User, device_id: int, title: str, change_type: str,
                          risk_level: str, start: datetime, end: datetime,
                          description: str | None, rollback_plan: str) -> int:   # FUNC-04
    _require_role(actor, "REQUESTER", "ADMIN")
    _validate_period(start, end)
    try:
        with conn.transaction():
            dev = conn.execute(QRY_04, (device_id,)).fetchone()
            if dev is None:
                raise NotFound(f"장비 {device_id}가 없습니다.")
            if dev["status"] != "ACTIVE":
                raise InvalidState("폐기된 장비에는 작업을 신청할 수 없습니다.")
            row = conn.execute(QRY_05, (device_id, actor.user_id, title, change_type, risk_level,
                                        description, rollback_plan, start, end)).fetchone()
            conn.execute(QRY_06, (row["request_id"], None, "PENDING", actor.user_id, "신청 등록"))
            return row["request_id"]
    except (errors.CheckViolation, errors.DataError) as e:
        raise InvalidInput(f"입력값이 업무 규칙에 맞지 않습니다. ({e.diag.constraint_name or e.diag.message_primary})") from None


def update_change_request(conn, actor: User, request_id: int, expected_version: int,
                          title: str, change_type: str, risk_level: str, start: datetime,
                          end: datetime, description: str | None, rollback_plan: str) -> int:  # FUNC-05
    _validate_period(start, end)
    try:
        with conn.transaction():
            row = conn.execute(QRY_07, (title, change_type, risk_level, description, rollback_plan,
                                        start, end, request_id, actor.user_id, expected_version)).fetchone()
            if row is None:
                raise StaleVersion("다른 사용자가 먼저 수정했거나, 이미 처리된 신청입니다. 새로 고친 뒤 다시 시도하세요.")
            return row["version"]
    except (errors.CheckViolation, errors.DataError) as e:
        raise InvalidInput(f"입력값이 업무 규칙에 맞지 않습니다. ({e.diag.constraint_name or e.diag.message_primary})") from None


def _transition(conn, actor: User, request_id: int, allowed_from: tuple[str, ...],
                expected_version: int | None = None):
    """QRY-08로 신청 행을 잠그고 상태 전이가 가능한지 확인한다."""
    row = conn.execute(QRY_08, (request_id,)).fetchone()
    if row is None:
        raise NotFound(f"신청 {request_id}가 없습니다.")
    if row["status"] not in allowed_from:
        raise InvalidState(f"현재 상태({row['status']})에서는 처리할 수 없습니다.")
    if expected_version is not None and row["version"] != expected_version:
        raise StaleVersion("확인한 뒤에 신청 내용이 바뀌었습니다. 다시 확인하세요.")
    return row


def cancel_change_request(conn, actor: User, request_id: int, reason: str) -> None:  # FUNC-06
    def tx():
        with conn.transaction():
            row = _transition(conn, actor, request_id, ("PENDING", "APPROVED"))
            if row["requester_id"] != actor.user_id and actor.role != "ADMIN":
                raise PermissionDenied("본인 신청만 취소할 수 있습니다.")
            conn.execute(QRY_09, ("CANCELLED", request_id))
            conn.execute(QRY_06, (request_id, row["status"], "CANCELLED", actor.user_id, reason))
    with_deadlock_retry(tx)


def approve_change_request(conn, actor: User, request_id: int, expected_version: int,
                           reason: str = "승인") -> None:                    # FUNC-07
    _require_role(actor, "APPROVER", "ADMIN")

    def tx():
        with conn.transaction():
            row = _transition(conn, actor, request_id, ("PENDING",), expected_version)
            if row["requester_id"] == actor.user_id:
                raise PermissionDenied("본인이 신청한 작업은 승인할 수 없습니다.")
            conn.execute(QRY_10, ("APPROVED", actor.user_id, request_id))   # EXCLUDE 제약 검사
            _fail_point("approve_after_update")
            conn.execute(QRY_06, (request_id, "PENDING", "APPROVED", actor.user_id, reason))

    try:
        with_deadlock_retry(tx)
    except errors.ExclusionViolation:
        conflicts = find_conflicts(conn, request_id)
        detail = ", ".join(f"#{c['request_id']} {c['start_at']:%m-%d %H:%M}~{c['end_at']:%H:%M}" for c in conflicts)
        raise ScheduleConflict(f"같은 장비에 이미 승인된 작업과 시간이 겹칩니다: {detail}") from None


def reject_change_request(conn, actor: User, request_id: int, expected_version: int,
                          reason: str) -> None:                              # FUNC-08
    _require_role(actor, "APPROVER", "ADMIN")
    if not reason or not reason.strip():
        raise InvalidInput("반려 사유를 입력하세요.")

    def tx():
        with conn.transaction():
            row = _transition(conn, actor, request_id, ("PENDING",), expected_version)
            if row["requester_id"] == actor.user_id:
                raise PermissionDenied("본인이 신청한 작업은 반려할 수 없습니다.")
            conn.execute(QRY_10, ("REJECTED", actor.user_id, request_id))
            conn.execute(QRY_06, (request_id, "PENDING", "REJECTED", actor.user_id, reason))
    with_deadlock_retry(tx)


def start_change_work(conn, actor: User, request_id: int) -> None:          # FUNC-09
    def tx():
        with conn.transaction():
            row = _transition(conn, actor, request_id, ("APPROVED",))
            if row["requester_id"] != actor.user_id and actor.role != "ADMIN":
                raise PermissionDenied("작업 신청자만 작업을 시작할 수 있습니다.")
            conn.execute(QRY_09, ("IN_PROGRESS", request_id))
            conn.execute(QRY_06, (request_id, "APPROVED", "IN_PROGRESS", actor.user_id, "작업 시작"))
    with_deadlock_retry(tx)


def record_change_result(conn, actor: User, request_id: int, outcome: str,
                         actual_start: datetime, actual_end: datetime, note: str | None) -> None:  # FUNC-10
    status = {"SUCCESS": "COMPLETED", "FAILED": "FAILED", "ROLLED_BACK": "ROLLED_BACK"}.get(outcome)
    if status is None:
        raise InvalidInput("결과는 SUCCESS, FAILED, ROLLED_BACK 중 하나입니다.")

    def tx():
        with conn.transaction():
            row = _transition(conn, actor, request_id, ("IN_PROGRESS",))
            if row["requester_id"] != actor.user_id and actor.role != "ADMIN":
                raise PermissionDenied("작업 신청자만 결과를 기록할 수 있습니다.")
            conn.execute(QRY_11, (request_id, outcome, actual_start, actual_end, note, actor.user_id))
            conn.execute(QRY_09, (status, request_id))
            conn.execute(QRY_06, (request_id, "IN_PROGRESS", status, actor.user_id, "작업 결과 기록"))
    try:
        with_deadlock_retry(tx)
    except errors.CheckViolation:
        raise InvalidInput("실제 종료 시각은 시작 시각보다 늦어야 합니다.") from None


def search_change_requests(conn, *, device_id=None, change_type=None, status=None, risk_level=None,
                           keyword=None, from_at=None, to_at=None, sort="start",
                           page: int = 1, size: int = 20) -> tuple[list[dict], int]:  # FUNC-11
    if sort not in SORT_COLUMNS:
        raise InvalidInput(f"정렬 기준은 {', '.join(SORT_COLUMNS)} 중 하나입니다.")
    page, size = max(page, 1), min(max(size, 1), 100)
    sql = QRY_12.format(order_by=SORT_COLUMNS[sort] + ", cr.request_id")
    rows = conn.execute(sql, {
        "device_id": device_id, "change_type": change_type, "status": status,
        "risk_level": risk_level, "keyword": keyword, "from_at": from_at, "to_at": to_at,
        "limit": size, "offset": (page - 1) * size,
    }).fetchall()
    return rows, (rows[0]["total_count"] if rows else 0)


def get_device_schedule(conn, device_id: int, from_at: datetime, to_at: datetime) -> list[dict]:  # FUNC-12
    return conn.execute(QRY_13, (device_id, from_at, to_at)).fetchall()


def find_conflicts(conn, request_id: int) -> list[dict]:                    # FUNC-13
    return conn.execute(QRY_14, (request_id,)).fetchall()


def list_pending_approvals(conn, actor: User, page: int = 1, size: int = 20) -> list[dict]:  # FUNC-14
    _require_role(actor, "APPROVER", "ADMIN")
    return conn.execute(QRY_15, (actor.user_id, size, (page - 1) * size)).fetchall()


def get_change_stats(conn, from_at: datetime, to_at: datetime) -> dict:     # FUNC-15
    return {
        "monthly": conn.execute(QRY_16, (from_at, to_at)).fetchall(),
        "success_by_type": conn.execute(QRY_17, (from_at, to_at)).fetchall(),
    }


def get_change_detail(conn, request_id: int) -> dict:                       # FUNC-16
    detail = conn.execute(QRY_18, (request_id,)).fetchone()
    if detail is None:
        raise NotFound(f"신청 {request_id}가 없습니다.")
    detail["history"] = conn.execute(QRY_19, (request_id,)).fetchall()
    return detail
