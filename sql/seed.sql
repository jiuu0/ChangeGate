-- ChangeGate seed data
-- 실행: psql -d changegate -f seed.sql   (schema.sql 실행 후)
-- 모든 사용자의 초기 비밀번호: changegate123
-- 날짜는 실행 시점(now()) 기준으로 만들어지므로 언제 실행해도 "과거 이력 + 앞으로의 일정"이 함께 생긴다.

SET TIME ZONE 'Asia/Seoul';
BEGIN;

INSERT INTO department (dept_name) VALUES
    ('인프라운영팀'), ('네트워크팀'), ('정보보안팀'), ('서비스개발팀');

-- user_id 1~8
INSERT INTO app_user (login_id, password_hash, user_name, role, dept_id) VALUES
    ('admin',         'pbkdf2:sha256:600000$9RDiLGMEkvBuieAo$69e88bd4914d76561c8aaf891c9dd4108267e28ef610ccdb16f1d47192a5bdd8', '관리자', 'ADMIN',     1),
    ('kim_approver',  'pbkdf2:sha256:600000$9RDiLGMEkvBuieAo$69e88bd4914d76561c8aaf891c9dd4108267e28ef610ccdb16f1d47192a5bdd8', '김승인', 'APPROVER',  1),
    ('lee_approver',  'pbkdf2:sha256:600000$9RDiLGMEkvBuieAo$69e88bd4914d76561c8aaf891c9dd4108267e28ef610ccdb16f1d47192a5bdd8', '이승인', 'APPROVER',  2),
    ('park_req',      'pbkdf2:sha256:600000$9RDiLGMEkvBuieAo$69e88bd4914d76561c8aaf891c9dd4108267e28ef610ccdb16f1d47192a5bdd8', '박신청', 'REQUESTER', 1),
    ('choi_req',      'pbkdf2:sha256:600000$9RDiLGMEkvBuieAo$69e88bd4914d76561c8aaf891c9dd4108267e28ef610ccdb16f1d47192a5bdd8', '최신청', 'REQUESTER', 2),
    ('jung_req',      'pbkdf2:sha256:600000$9RDiLGMEkvBuieAo$69e88bd4914d76561c8aaf891c9dd4108267e28ef610ccdb16f1d47192a5bdd8', '정신청', 'REQUESTER', 3),
    ('han_req',       'pbkdf2:sha256:600000$9RDiLGMEkvBuieAo$69e88bd4914d76561c8aaf891c9dd4108267e28ef610ccdb16f1d47192a5bdd8', '한신청', 'REQUESTER', 4),
    ('yoon_approver', 'pbkdf2:sha256:600000$9RDiLGMEkvBuieAo$69e88bd4914d76561c8aaf891c9dd4108267e28ef610ccdb16f1d47192a5bdd8', '윤승인', 'APPROVER',  3);

-- device_id 1: 시연용 장비 (대량 데이터 없음)
INSERT INTO device (hostname, device_type, mgmt_ip, location, dept_id) VALUES
    ('core-sw-01', 'SWITCH', '10.0.0.1', 'IDC-A 1층 R01', 2);

-- device_id 2~51: 대량 데이터용 장비 50대
INSERT INTO device (hostname, device_type, mgmt_ip, location, dept_id)
SELECT
    t.prefix || '-' || lpad(n::text, 2, '0'),
    t.dtype,
    ('10.0.' || t.octet || '.' || (10 + n))::inet,
    'IDC-' || (CASE WHEN n % 2 = 0 THEN 'A' ELSE 'B' END) || ' R' || lpad((n % 12 + 1)::text, 2, '0'),
    t.dept
FROM (VALUES ('web', 'SERVER',   1, 4),
             ('db',  'SERVER',   2, 1),
             ('sw',  'SWITCH',   3, 2),
             ('rt',  'ROUTER',   4, 2),
             ('fw',  'FIREWALL', 5, 3)) AS t(prefix, dtype, octet, dept)
CROSS JOIN generate_series(1, 10) AS n;

-- 시연용 신청 (request_id 1, 2): core-sw-01, 내일 02:00~04:00 / 03:00~05:00 → 시간이 겹침
INSERT INTO change_request (device_id, requester_id, title, change_type, risk_level,
                            description, rollback_plan, planned_period, created_at, updated_at)
VALUES
    (1, 4, '코어 스위치 펌웨어 업그레이드', 'PATCH', 'HIGH',
     'NX-OS 10.2 → 10.3 업그레이드', '이전 이미지로 부팅 변수 변경 후 재부팅',
     tstzrange(date_trunc('day', now()) + interval '1 day 2 hours',
               date_trunc('day', now()) + interval '1 day 4 hours', '[)'),
     now() - interval '1 hour', now() - interval '1 hour'),
    (1, 5, '코어 스위치 VLAN 추가', 'CONFIG', 'MEDIUM',
     'VLAN 300 생성 및 트렁크 허용', 'VLAN 300 삭제 및 트렁크 설정 원복',
     tstzrange(date_trunc('day', now()) + interval '1 day 3 hours',
               date_trunc('day', now()) + interval '1 day 5 hours', '[)'),
     now() - interval '30 minutes', now() - interval '30 minutes');

-- 대량 신청: 장비 50대 × 200일 = 10,000건 (장비당 하루 1건이라 확정 일정끼리 겹치지 않음)
WITH g AS (
    SELECT d AS device_id, i,
           date_trunc('day', now()) - interval '170 days' + i * interval '1 day'
               + ((d * 7 + i * 13) % 20 + 1) * interval '1 hour' AS s,
           ((d + i) % 4 + 1) * interval '1 hour' AS dur
    FROM generate_series(2, 51) AS d, generate_series(0, 199) AS i
), h AS (
    SELECT g.*,
           CASE WHEN s < now() THEN
                    CASE (device_id + i) % 20
                         WHEN 0 THEN 'REJECTED' WHEN 1 THEN 'CANCELLED'
                         WHEN 2 THEN 'FAILED'   WHEN 3 THEN 'ROLLED_BACK'
                         ELSE 'COMPLETED' END
                ELSE CASE (device_id + i) % 3 WHEN 1 THEN 'APPROVED' ELSE 'PENDING' END
           END AS st
    FROM g
)
INSERT INTO change_request (device_id, requester_id, approver_id, title, change_type, risk_level,
                            description, rollback_plan, planned_period, status, decided_at,
                            created_at, updated_at)
SELECT device_id,
       (device_id + i) % 4 + 4,
       CASE WHEN st IN ('PENDING', 'CANCELLED') THEN NULL
            ELSE (ARRAY[2, 3, 8])[(device_id + i) % 3 + 1] END,
       (ARRAY['정기 점검', '보안 패치 적용', '설정 변경', '애플리케이션 배포'])[(device_id + i) % 4 + 1],
       (ARRAY['MAINTENANCE', 'PATCH', 'CONFIG', 'DEPLOY'])[(device_id + i) % 4 + 1],
       (ARRAY['LOW', 'MEDIUM', 'HIGH'])[(device_id * 3 + i) % 3 + 1],
       '자동 생성된 작업 설명',
       '작업 전 백업으로 원복',
       tstzrange(s, s + dur, '[)'),
       st,
       CASE WHEN st IN ('PENDING', 'CANCELLED') THEN NULL ELSE s - interval '2 days' END,
       s - interval '3 days',
       s - interval '3 days'
FROM h;

-- 상태 이력: 등록
INSERT INTO change_status_history (request_id, from_status, to_status, changed_by, changed_at, reason)
SELECT request_id, NULL, 'PENDING', requester_id, created_at, '신청 등록'
FROM change_request;

-- 상태 이력: 승인 / 반려 / 취소
INSERT INTO change_status_history (request_id, from_status, to_status, changed_by, changed_at, reason)
SELECT request_id, 'PENDING',
       CASE WHEN status = 'REJECTED' THEN 'REJECTED'
            WHEN status = 'CANCELLED' THEN 'CANCELLED' ELSE 'APPROVED' END,
       COALESCE(approver_id, requester_id),
       COALESCE(decided_at, created_at + interval '1 day'),
       CASE WHEN status = 'REJECTED' THEN '작업 시간대 조정 필요'
            WHEN status = 'CANCELLED' THEN '신청자 취소' ELSE '승인' END
FROM change_request
WHERE status <> 'PENDING';

-- 상태 이력: 작업 시작, 작업 종료
INSERT INTO change_status_history (request_id, from_status, to_status, changed_by, changed_at, reason)
SELECT request_id, 'APPROVED', 'IN_PROGRESS', requester_id, lower(planned_period), '작업 시작'
FROM change_request WHERE status IN ('COMPLETED', 'FAILED', 'ROLLED_BACK');

INSERT INTO change_status_history (request_id, from_status, to_status, changed_by, changed_at, reason)
SELECT request_id, 'IN_PROGRESS', status, requester_id, upper(planned_period), '작업 결과 기록'
FROM change_request WHERE status IN ('COMPLETED', 'FAILED', 'ROLLED_BACK');

-- 작업 결과
INSERT INTO change_result (request_id, outcome, actual_start, actual_end, result_note,
                           recorded_by, recorded_at)
SELECT request_id,
       CASE status WHEN 'COMPLETED' THEN 'SUCCESS' ELSE status END,
       lower(planned_period),
       upper(planned_period) - interval '10 minutes',
       CASE status WHEN 'COMPLETED' THEN '정상 완료'
                   WHEN 'FAILED' THEN '작업 실패, 서비스 영향 없음'
                   ELSE '오류 발생으로 롤백 계획 수행' END,
       requester_id,
       upper(planned_period)
FROM change_request WHERE status IN ('COMPLETED', 'FAILED', 'ROLLED_BACK');

COMMIT;
ANALYZE;
