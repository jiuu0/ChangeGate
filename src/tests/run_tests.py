"""명세서 Test 시트(TEST-01 ~ TEST-10)를 자동으로 실행한다.

실행: CG_DSN="dbname=changegate" python tests/run_tests.py
매 테스트 전에 schema.sql + seed.sql로 DB를 초기화한다 (psql 필요).
"""
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from changegate import services as s  # noqa: E402
from changegate.db import (AppError, InvalidInput, PermissionDenied,  # noqa: E402
                           ScheduleConflict, StaleVersion, connect)

ROOT = os.path.join(os.path.dirname(__file__), "..")
from changegate.db import DSN  # noqa: E402  (.env 또는 환경변수에서 읽음)
PW = "changegate123"
results = []


def reset_db():
    for f in ("schema.sql", "seed.sql"):
        subprocess.run(["psql", DSN, "-q", "-v", "ON_ERROR_STOP=1", "-f", os.path.join(ROOT, "..", "sql", f)],
                       check=True, capture_output=True)


def cli(user, *args, env=None):
    e = dict(os.environ, CG_PASSWORD=PW, **(env or {}))
    return subprocess.Popen([sys.executable, "-m", "changegate.cli", "--user", user, *map(str, args)],
                            cwd=ROOT, env=e, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def one(conn, sql, *params):
    return conn.execute(sql, params).fetchone()


def case(test_id, title):
    def deco(fn):
        reset_db()
        try:
            detail = fn()
            results.append((test_id, title, "통과", detail))
        except AssertionError as e:
            results.append((test_id, title, "실패", str(e)))
        return fn
    return deco


def tomorrow(h, m=0):
    d = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return d + timedelta(hours=h, minutes=m)


@case("TEST-01", "정상 흐름: 신청 → 승인 → 작업 시작 → 결과 기록")
def t01():
    with connect() as c:
        req = s.login(c, "park_req", PW); apv = s.login(c, "kim_approver", PW)
        rid = s.create_change_request(c, req, 2, "웹서버 보안 패치", "PATCH", "MEDIUM",
                                      tomorrow(22), tomorrow(23), None, "이전 버전으로 다운그레이드")
        s.approve_change_request(c, apv, rid, 1)
        s.start_change_work(c, req, rid)
        s.record_change_result(c, req, rid, "SUCCESS", tomorrow(22, 5), tomorrow(22, 40), "정상 완료")
        st = one(c, "SELECT status, version FROM change_request WHERE request_id=%s", rid)
        h = one(c, "SELECT count(*) n FROM change_status_history WHERE request_id=%s", rid)["n"]
        r = one(c, "SELECT outcome FROM change_result WHERE request_id=%s", rid)
        assert (st["status"], st["version"], h, r["outcome"]) == ("COMPLETED", 4, 4, "SUCCESS"), (st, h, r)
        return f"status=COMPLETED, version=4, 이력 4건, change_result 1건(SUCCESS)"


@case("TEST-02", "동시 승인: 같은 장비·겹치는 시간대 신청 #1, #2를 두 승인자가 동시에 승인")
def t02():
    a = cli("kim_approver", "approve", 1, "--version", 1,
            env={"CG_PAUSE_POINT": "approve_after_update:2"})
    time.sleep(0.8)  # A가 UPDATE 후 커밋 전인 상태
    t0 = time.time()
    b = cli("lee_approver", "approve", 2, "--version", 1)
    out_b = b.communicate()[0]; waited = time.time() - t0
    out_a = a.communicate()[0]
    with connect() as c:
        rows = c.execute("SELECT request_id, status FROM change_request WHERE request_id IN (1,2) ORDER BY 1").fetchall()
    assert a.returncode == 0 and b.returncode == 1, (out_a, out_b)
    assert [r["status"] for r in rows] == ["APPROVED", "PENDING"], rows
    assert "겹칩니다" in out_b and waited > 0.8, (out_b, waited)
    return f"A 성공, B는 A 커밋까지 {waited:.1f}초 대기 후 '{out_b.strip().splitlines()[-1]}' / #1 APPROVED, #2 PENDING"


@case("TEST-03", "동시 승인 경쟁 20회 반복 (대기 지점 없이 동시에 실행)")
def t03():
    ok = 0
    for i in range(20):
        with connect() as c:
            c.execute("UPDATE change_request SET status='PENDING', approver_id=NULL, decided_at=NULL, version=1 "
                      "WHERE request_id IN (1,2)")
            c.execute("DELETE FROM change_status_history WHERE request_id IN (1,2) AND to_status<>'PENDING'")
        barrier = threading.Barrier(2); out = {}

        def run(user, rid):
            with connect() as c:
                me = s.login(c, user, PW)
                barrier.wait()
                try:
                    s.approve_change_request(c, me, rid, 1); out[rid] = "ok"
                except ScheduleConflict:
                    out[rid] = "conflict"
        th = [threading.Thread(target=run, args=a) for a in (("kim_approver", 1), ("lee_approver", 2))]
        [t.start() for t in th]; [t.join() for t in th]
        with connect() as c:
            n = one(c, "SELECT count(*) n FROM change_request WHERE request_id IN (1,2) AND status='APPROVED'")["n"]
        assert sorted(out.values()) == ["conflict", "ok"] and n == 1, (i, out, n)
        ok += 1
    return f"{ok}/20회 모두 1건 승인·1건 충돌 오류, APPROVED는 항상 1건"


@case("TEST-04", "잘못된 입력: 종료 ≤ 시작, 허용되지 않는 위험도, 중복 호스트명, 잘못된 IP")
def t04():
    msgs = []
    with connect() as c:
        req = s.login(c, "park_req", PW); adm = s.login(c, "admin", PW)
        before = one(c, "SELECT (SELECT count(*) FROM change_request) r, (SELECT count(*) FROM device) d")
        for fn in (lambda: s.create_change_request(c, req, 2, "x", "PATCH", "LOW", tomorrow(5), tomorrow(4), None, "r"),
                   lambda: s.create_change_request(c, req, 2, "x", "PATCH", "CRITICAL", tomorrow(5), tomorrow(6), None, "r"),
                   lambda: s.create_change_request(c, req, 2, "x", "PATCH", "LOW", tomorrow(5), tomorrow(6), None, "  "),
                   lambda: s.create_device(c, adm, "web-01", "SERVER", "10.9.9.9", None, 1),
                   lambda: s.create_device(c, adm, "new-01", "SERVER", "999.1.1.1", None, 1)):
            try:
                fn(); raise AssertionError("오류가 발생하지 않음")
            except InvalidInput as e:
                msgs.append(str(e))
        after = one(c, "SELECT (SELECT count(*) FROM change_request) r, (SELECT count(*) FROM device) d")
        assert before == after, (before, after)
    return f"5건 모두 거부, 추가된 행 0건"


@case("TEST-05", "갱신 손실 방지: 같은 신청(version 1)을 두 화면에서 차례로 수정")
def t05():
    with connect() as c:
        req = s.login(c, "park_req", PW)
        v = s.update_change_request(c, req, 1, 1, "코어 스위치 펌웨어 업그레이드", "PATCH", "HIGH",
                                    tomorrow(6), tomorrow(8), None, "이전 이미지로 재부팅")
        try:
            s.update_change_request(c, req, 1, 1, "코어 스위치 펌웨어 업그레이드", "PATCH", "HIGH",
                                    tomorrow(9), tomorrow(10), None, "이전 이미지로 재부팅")
            raise AssertionError("두 번째 수정이 성공함")
        except StaleVersion:
            pass
        r = one(c, "SELECT version, lower(planned_period) s FROM change_request WHERE request_id=1")
        assert v == 2 and r["version"] == 2 and r["s"] == tomorrow(6), r
    return "첫 수정 성공(version 2), 두 번째 수정은 '다른 사용자가 먼저 수정' 오류, 첫 수정 내용 유지"


@case("TEST-06", "실행 중 중단: 승인 UPDATE 직후 이력 저장 전에 프로세스 강제 종료")
def t06():
    p = cli("kim_approver", "approve", 1, "--version", 1, env={"CG_FAIL_POINT": "approve_after_update"})
    out = p.communicate()[0]
    with connect() as c:
        r = one(c, "SELECT status, approver_id, version FROM change_request WHERE request_id=1")
        h = one(c, "SELECT count(*) n FROM change_status_history WHERE request_id=1")["n"]
        locks = one(c, "SELECT count(*) n FROM pg_stat_activity WHERE state='idle in transaction'")["n"]
    assert p.returncode == 137 and r["status"] == "PENDING" and r["approver_id"] is None and h == 1, (out, r, h)
    return f"종료 코드 137, status=PENDING·approver 없음·version 1 유지, 이력 1건(등록만), 남은 트랜잭션 {locks}건"


@case("TEST-07", "권한 위반: 신청자가 승인 시도, 승인자가 자기 신청 승인 시도")
def t07():
    with connect() as c:
        req = s.login(c, "park_req", PW); adm = s.login(c, "admin", PW)
        try:
            s.approve_change_request(c, req, 1, 1); raise AssertionError("신청자 승인 성공")
        except PermissionDenied:
            pass
        rid = s.create_change_request(c, adm, 3, "관리자 직접 신청", "CONFIG", "LOW",
                                      tomorrow(20), tomorrow(21), None, "원복")
        try:
            s.approve_change_request(c, adm, rid, 1); raise AssertionError("자기 신청 승인 성공")
        except PermissionDenied:
            pass
        try:  # 응용 검사를 우회해 DB에 직접 넣어도 CHECK 제약이 막는다
            c.execute("UPDATE change_request SET status='APPROVED', approver_id=requester_id, decided_at=now() "
                      "WHERE request_id=%s", (rid,))
            raise AssertionError("DB CHECK 미동작")
        except Exception as e:
            assert "change_request_check" in str(e), e
    return "두 경우 모두 권한 오류, DB 직접 UPDATE도 CHECK 제약으로 거부"


@case("TEST-08", "SQL 인젝션: 검색어에 ' OR 1=1 -- 입력")
def t08():
    with connect() as c:
        rows, total = s.search_change_requests(c, keyword="' OR 1=1 --",
                                               from_at=tomorrow(-24 * 200), to_at=tomorrow(24 * 60))
        n = one(c, "SELECT count(*) n FROM change_request")["n"]
        try:
            s.search_change_requests(c, sort="start; DROP TABLE device")
            raise AssertionError("정렬 인젝션 허용")
        except InvalidInput:
            pass
        assert total == 0 and n == 10002
    return "검색 결과 0건(문자열로만 처리), 정렬 값 조작은 화이트리스트로 거부, 데이터 변화 없음"


@case("TEST-09", "결과 기록 실패 시 롤백: 실제 종료 시각이 시작보다 이른")
def t09():
    with connect() as c:
        req = s.login(c, "park_req", PW); apv = s.login(c, "kim_approver", PW)
        rid = s.create_change_request(c, req, 4, "DB 파라미터 변경", "CONFIG", "LOW",
                                      tomorrow(1), tomorrow(2), None, "파라미터 원복")
        s.approve_change_request(c, apv, rid, 1); s.start_change_work(c, req, rid)
        try:
            s.record_change_result(c, req, rid, "SUCCESS", tomorrow(2), tomorrow(1), None)
            raise AssertionError("잘못된 결과 기록 성공")
        except InvalidInput:
            pass
        r = one(c, "SELECT status FROM change_request WHERE request_id=%s", rid)["status"]
        n = one(c, "SELECT count(*) n FROM change_result WHERE request_id=%s", rid)["n"]
        h = one(c, "SELECT count(*) n FROM change_status_history WHERE request_id=%s", rid)["n"]
        assert (r, n, h) == ("IN_PROGRESS", 0, 3), (r, n, h)
    return "결과 INSERT 실패 → 상태 IN_PROGRESS 유지, change_result 0건, 이력 3건(변화 없음)"


@case("TEST-10", "인덱스: 장비별 일정 조회 실행 계획 비교 (10,002건)")
def t10():
    q = s.QRY_13
    params = (10, tomorrow(-24 * 30), tomorrow(24 * 30))
    with connect() as c:
        plan_on = "\n".join(r["QUERY PLAN"] for r in c.execute("EXPLAIN ANALYZE " + q, params).fetchall())
        with c.transaction():
            c.execute("SET LOCAL enable_indexscan = off"); c.execute("SET LOCAL enable_bitmapscan = off")
            plan_off = "\n".join(r["QUERY PLAN"] for r in c.execute("EXPLAIN ANALYZE " + q, params).fetchall())
    used = "ex_change_request_no_overlap" in plan_on
    t_on = float(plan_on.split("Execution Time: ")[1].split(" ")[0])
    t_off = float(plan_off.split("Execution Time: ")[1].split(" ")[0])
    assert used and "Seq Scan on change_request" in plan_off, plan_on
    print("\n[TEST-10 인덱스 사용]\n" + plan_on + "\n[TEST-10 인덱스 미사용]\n" + plan_off)
    return f"ex_change_request_no_overlap(GiST) 인덱스 사용 {t_on:.3f} ms / 순차 탐색 {t_off:.3f} ms"


print()
for tid, title, res, detail in results:
    print(f"{tid} [{res}] {title}\n        → {detail}")
print(f"\n통과 {sum(r[2] == '통과' for r in results)}/{len(results)}")
