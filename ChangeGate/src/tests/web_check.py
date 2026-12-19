"""웹 화면 점검: 서버를 띄우고 브라우저로 주요 흐름을 따라가며 스크린샷을 남긴다.
실행: CG_DSN=... python tests/web_check.py <스크린샷 폴더>
"""
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright

ROOT = os.path.join(os.path.dirname(__file__), "..")
OUT = sys.argv[1] if len(sys.argv) > 1 else "shots"
os.makedirs(OUT, exist_ok=True)
sys.path.insert(0, ROOT)
from changegate.db import DSN  # noqa: E402  (.env 또는 환경변수에서 읽음)
PORT = 5077
BASE = f"http://127.0.0.1:{PORT}"
KST = ZoneInfo("Asia/Seoul")
fails = []


def reset():
    for f in ("schema.sql", "seed.sql"):
        subprocess.run(["psql", DSN, "-q", "-v", "ON_ERROR_STOP=1", "-f", os.path.join(ROOT, "..", "sql", f)],
                       check=True, capture_output=True)


def server(env_extra=None):
    env = dict(os.environ, CG_SECRET="test-secret", **(env_extra or {}))
    p = subprocess.Popen([sys.executable, "-m", "flask", "--app", "changegate.web", "run", "--port", str(PORT)],
                         cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    for _ in range(50):
        try:
            import urllib.request
            urllib.request.urlopen(BASE + "/login", timeout=1)
            return p
        except Exception:
            time.sleep(0.2)
    raise RuntimeError(p.stdout.read())


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        fails.append(msg)


def login(page, user):
    page.goto(BASE + "/login")
    page.fill("#login_id", user)
    page.fill("#password", "changegate123")
    page.click("button:has-text('로그인')")


def flash(page):
    el = page.query_selector(".flash")
    return el.inner_text() if el else ""


def d(days, h, m=0):
    t = datetime.now(KST).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=days, hours=h, minutes=m)
    return t.strftime("%Y-%m-%dT%H:%M")


reset()
srv = server()
try:
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        ctx = b.new_context(viewport={"width": 1280, "height": 860})
        pg = ctx.new_page()
        errors_seen = []
        pg.on("console", lambda m: errors_seen.append(m.text) if m.type == "error" else None)

        print("[로그인]")
        pg.goto(BASE + "/requests")
        check("/login" in pg.url, "로그인 안 하면 로그인 화면으로 이동")
        pg.screenshot(path=f"{OUT}/01_login.png")
        pg.fill("#login_id", "park_req"); pg.fill("#password", "wrong"); pg.click("button:has-text('로그인')")
        check("올바르지 않습니다" in flash(pg), "잘못된 비밀번호 거부")
        login(pg, "park_req")
        check(pg.url.endswith("/requests"), "신청자 로그인 후 신청 목록")
        pg.screenshot(path=f"{OUT}/02_requests.png", full_page=False)

        print("[검색]")
        pg.select_option("select[name=status]", "PENDING"); pg.select_option("select[name=risk]", "HIGH")
        pg.click("button:has-text('검색')")
        total = int(re.search(r"전체 ([\d,]+)건", pg.inner_text(".sub")).group(1).replace(",", ""))
        check(total > 0 and pg.locator("table.list tr").count() > 1, f"상태·위험도 복합 검색 {total}건")
        pg.goto(BASE + "/requests?keyword=%27+OR+1%3D1+--")
        check("전체 0건" in pg.inner_text(".sub"), "SQL 인젝션 키워드는 0건")
        pg.goto(BASE + "/requests?sort=start;DROP")
        check("정렬 기준" in flash(pg), "허용되지 않은 정렬 거부")

        print("[신청 등록]")
        pg.goto(BASE + "/requests/new")
        pg.select_option("select[name=device_id]", "2")  # web-01
        pg.fill("input[name=title]", "웹서버 OpenSSL 보안 패치")
        pg.select_option("select[name=change_type]", "PATCH"); pg.select_option("select[name=risk_level]", "MEDIUM")
        pg.fill("input[name=start]", d(3, 1)); pg.fill("input[name=end]", d(3, 0))
        pg.fill("textarea[name=rollback_plan]", "패키지 이전 버전으로 다운그레이드")
        pg.click("button:has-text('신청')")
        check("종료 시각은 시작 시각보다" in flash(pg), "종료 ≤ 시작 거부, 입력값 유지")
        check(pg.input_value("input[name=title]") == "웹서버 OpenSSL 보안 패치", "오류 뒤 입력값이 남아 있음")
        pg.fill("input[name=end]", d(3, 2))
        pg.click("button:has-text('신청')")
        check("신청했습니다" in flash(pg), "정상 신청")
        rid = int(re.search(r"/requests/(\d+)", pg.url).group(1))
        pg.screenshot(path=f"{OUT}/03_detail_pending.png", full_page=True)

        print("[수정 + 갱신 손실]")
        pg.click("a:has-text('수정')")
        edit_url = pg.url
        pg2 = ctx.new_page(); pg2.goto(edit_url)               # 같은 사용자, 두 번째 탭(v1)
        pg.fill("input[name=title]", "웹서버 OpenSSL 보안 패치 (3.0.15)"); pg.click("button:has-text('저장')")
        check("수정했습니다" in flash(pg), "첫 번째 탭 저장")
        pg2.fill("input[name=title]", "다른 탭에서 수정"); pg2.click("button:has-text('저장')")
        check("먼저 수정" in flash(pg2), "두 번째 탭(옛 버전) 저장 거부")
        pg2.screenshot(path=f"{OUT}/04_lost_update.png")
        pg2.close()

        print("[권한]")
        pg.goto(BASE + "/approvals")
        check("승인자만" in flash(pg), "신청자는 승인 대기 목록 접근 불가")
        r = ctx.request.post(f"{BASE}/requests/{rid}/approve", form={"version": "2"})
        check(r.status == 400, "CSRF 토큰 없는 POST 거부")
        pg.click("button:has-text('로그아웃')")

        print("[승인]")
        login(pg, "kim_approver")
        check(pg.url.endswith("/approvals"), "승인자 로그인 후 승인 대기")
        badge = pg.locator("tr:has-text('#2') .warn-badge").count()
        pg.screenshot(path=f"{OUT}/05_approvals.png")
        pg.goto(f"{BASE}/requests/{rid}")
        pg.click("form[action$='/approve'] button")
        check("승인했습니다" in flash(pg), "승인 성공")
        pg.click("button:has-text('로그아웃')")

        print("[작업 시작·결과]")
        login(pg, "park_req")
        pg.goto(f"{BASE}/requests/{rid}")
        pg.click("button:has-text('작업 시작')")
        check("작업을 시작" in flash(pg), "작업 시작")
        pg.fill("input[name=actual_start]", d(3, 1, 30)); pg.fill("input[name=actual_end]", d(3, 1, 10))
        pg.click("button:has-text('결과 기록')")
        check("늦어야 합니다" in flash(pg), "실제 종료 < 시작 거부(롤백)")
        pg.fill("input[name=actual_start]", d(3, 1, 5)); pg.fill("input[name=actual_end]", d(3, 1, 40))
        pg.fill("textarea[name=note]", "패치 적용 및 서비스 정상 확인")
        pg.click("button:has-text('결과 기록')")
        check("결과를 기록" in flash(pg), "결과 기록")
        body = pg.inner_text("body")
        check("완료" in pg.inner_text("h1") and body.count("박신청") >= 3, "완료 상태와 이력 표시")
        pg.screenshot(path=f"{OUT}/06_detail_completed.png", full_page=True)

        print("[장비·일정·통계]")
        pg.goto(BASE + "/devices")
        pg.screenshot(path=f"{OUT}/07_devices.png")
        pg.click("a:has-text('web-01')")
        check(pg.locator(".slot").count() > 0, "일정표 막대 표시")
        pg.screenshot(path=f"{OUT}/08_schedule.png", full_page=True)
        pg.goto(BASE + "/stats")
        check(pg.locator(".bar").count() > 3, "통계 막대 표시")
        pg.screenshot(path=f"{OUT}/09_stats.png", full_page=True)
        pg.click("button:has-text('로그아웃')")

        print("[관리자 장비 등록]")
        login(pg, "admin")
        pg.goto(BASE + "/devices")
        pg.fill("input[name=hostname]", "web-01"); pg.fill("input[name=mgmt_ip]", "10.9.9.9"); pg.click("button:has-text('등록')")
        check("이미 등록된" in flash(pg), "중복 호스트명 거부")
        pg.fill("input[name=hostname]", "web-11"); pg.fill("input[name=mgmt_ip]", "999.1.1.1"); pg.click("button:has-text('등록')")
        check("형식" in flash(pg) or "규칙" in flash(pg), "잘못된 IP 거부")
        pg.fill("input[name=hostname]", "web-11"); pg.fill("input[name=mgmt_ip]", "10.0.1.21"); pg.click("button:has-text('등록')")
        check("등록했습니다" in flash(pg), "장비 등록")
        check(not errors_seen, f"브라우저 콘솔 오류 없음 {errors_seen[:2]}")
        pg.goto(BASE + "/requests/999999")
        check("찾는 페이지" in pg.inner_text("body"), "없는 신청은 404 화면")
        # 모바일 폭
        m = b.new_page(viewport={"width": 390, "height": 800})
        m.context.add_cookies(ctx.cookies())
        m.goto(BASE + "/requests")
        sw = m.evaluate("document.documentElement.scrollWidth")
        check(sw <= 392, f"모바일 폭에서 가로 스크롤 없음 ({sw}px)")
        m.screenshot(path=f"{OUT}/10_mobile.png")
        b.close()
finally:
    srv.terminate()

print("\n[동시 승인 — 브라우저 두 개]")
reset()
srv = server({"CG_PAUSE_POINT": "approve_after_update:3"})
try:
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        ka, la = b.new_context(), b.new_context()
        pk, pl = ka.new_page(), la.new_page()
        login(pk, "kim_approver"); login(pl, "lee_approver")
        pk.goto(BASE + "/requests/1"); pl.goto(BASE + "/requests/2")
        res = {}

        def go(page, key):
            page.click("form[action$='/approve'] button")
            page.wait_for_load_state()
            res[key] = (flash(page), time.time())
        t0 = time.time()
        th = threading.Thread(target=lambda: None)
        pk.evaluate("document.querySelector(\"form[action$='/approve']\").submit()")
        time.sleep(0.8)
        pl.click("form[action$='/approve'] button")
        msg_l, t_l = flash(pl), time.time() - t0
        pk.wait_for_selector(".flash")
        msg_k = flash(pk)
        check("승인했습니다" in msg_k, f"김승인: {msg_k}")
        check("겹칩니다" in msg_l and t_l > 2.0, f"이승인: {t_l:.1f}초 대기 후 '{msg_l}'")
        pl.screenshot(path=f"{OUT}/11_concurrent_conflict.png")
        pl.goto(BASE + "/requests/2")
        check("대기" in pl.inner_text("h1"), "#2는 대기 상태 유지")
        b.close()
finally:
    srv.terminate()

print(f"\n실패 {len(fails)}건" if fails else "\n모든 웹 점검 통과")
