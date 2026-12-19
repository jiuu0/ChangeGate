-- 장비별 확정 일정 조회(QRY-13)의 실행 계획을 인덱스 사용/미사용으로 비교한다.
-- 실행: psql -d changegate -f tests/explain_schedule.sql
\echo '== 인덱스 사용 =='
EXPLAIN ANALYZE
SELECT cr.request_id, cr.title, cr.status, cr.risk_level,
       lower(cr.planned_period) AS start_at, upper(cr.planned_period) AS end_at, u.user_name
FROM change_request cr
JOIN app_user u ON u.user_id = cr.requester_id
WHERE cr.device_id = 10
  AND cr.planned_period && tstzrange(now() - interval '30 days', now() + interval '30 days', '[)')
  AND cr.status IN ('APPROVED', 'IN_PROGRESS', 'COMPLETED', 'FAILED', 'ROLLED_BACK')
ORDER BY lower(cr.planned_period);

\echo '== 인덱스 미사용 (순차 탐색 강제) =='
BEGIN;
SET LOCAL enable_indexscan = off;
SET LOCAL enable_bitmapscan = off;
EXPLAIN ANALYZE
SELECT cr.request_id, cr.title, cr.status, cr.risk_level,
       lower(cr.planned_period) AS start_at, upper(cr.planned_period) AS end_at, u.user_name
FROM change_request cr
JOIN app_user u ON u.user_id = cr.requester_id
WHERE cr.device_id = 10
  AND cr.planned_period && tstzrange(now() - interval '30 days', now() + interval '30 days', '[)')
  AND cr.status IN ('APPROVED', 'IN_PROGRESS', 'COMPLETED', 'FAILED', 'ROLLED_BACK')
ORDER BY lower(cr.planned_period);
ROLLBACK;
