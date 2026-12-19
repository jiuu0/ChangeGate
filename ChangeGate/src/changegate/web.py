"""ChangeGate 웹 화면 (Flask). CLI와 같은 services 함수를 호출한다.

실행: CG_DSN="dbname=changegate" flask --app changegate.web run
동시 승인 시연: CG_PAUSE_POINT=approve_after_update:5 flask --app changegate.web run
"""
import os
import secrets
from datetime import datetime, timedelta
from functools import wraps
from zoneinfo import ZoneInfo

from flask import (Flask, abort, flash, g, redirect, render_template, request,
                   session, url_for)
from psycopg import errors

from . import services as s
from .db import AppError, connect

KST = ZoneInfo("Asia/Seoul")

app = Flask(__name__)
app.secret_key = os.environ.get("CG_SECRET") or secrets.token_hex(32)

STATUS = {
    "PENDING": ("대기", "pending"), "APPROVED": ("승인", "approved"), "REJECTED": ("반려", "rejected"),
    "CANCELLED": ("취소", "cancelled"), "IN_PROGRESS": ("작업 중", "progress"),
    "COMPLETED": ("완료", "completed"), "FAILED": ("실패", "failed"), "ROLLED_BACK": ("롤백", "failed"),
}
CHANGE_TYPES = {"MAINTENANCE": "정기 점검", "PATCH": "패치", "CONFIG": "설정 변경", "DEPLOY": "배포"}
RISKS = {"LOW": "낮음", "MEDIUM": "보통", "HIGH": "높음"}
DEVICE_TYPES = ["SERVER", "SWITCH", "ROUTER", "FIREWALL", "STORAGE"]
ROLES = {"REQUESTER": "신청자", "APPROVER": "승인자", "ADMIN": "관리자"}


# ------------------------------------------------------------------ 공통

def db():
    if "conn" not in g:
        g.conn = connect()
    return g.conn


@app.teardown_appcontext
def close_db(_exc):
    conn = g.pop("conn", None)
    if conn is not None:
        conn.close()


def current_user() -> s.User | None:
    u = session.get("user")
    return s.User(**u) if u else None


@app.context_processor
def inject():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return dict(me=current_user(), STATUS=STATUS, CHANGE_TYPES=CHANGE_TYPES, RISKS=RISKS,
                ROLES=ROLES, DEVICE_TYPES=DEVICE_TYPES, csrf=session["csrf"])


@app.before_request
def check_csrf():
    if request.method == "POST" and request.endpoint != "login":
        if request.form.get("csrf") != session.get("csrf"):
            abort(400, "잘못된 요청입니다. 페이지를 새로 고친 뒤 다시 시도하세요.")


def login_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        if current_user() is None:
            return redirect(url_for("login", next=request.path))
        return fn(*a, **kw)
    return wrapper


def parse_dt(value: str | None) -> datetime | None:
    """<input type="datetime-local"> 값(YYYY-MM-DDTHH:MM)을 한국 시간으로 해석한다."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value).replace(tzinfo=KST)
    except ValueError:
        raise s.InvalidInput("날짜·시각 형식이 올바르지 않습니다.") from None


def to_int(value, name="번호"):
    if value in (None, ""):
        return None
    try:
        return int(value)
    except ValueError:
        raise s.InvalidInput(f"{name}는 숫자여야 합니다.") from None


def safe_back(value: str | None, default: str) -> str:
    """돌아갈 주소는 이 사이트 안의 경로만 허용한다(오픈 리다이렉트 방지)."""
    return value if value and value.startswith("/") and not value.startswith("//") else default


def act(fn, success: str, back: str):
    """서비스 호출 결과를 메시지로 보여 주고 back으로 돌아간다."""
    try:
        fn()
        flash(success, "ok")
    except AppError as e:
        flash(str(e), "error")
    except errors.Error as e:  # 예상하지 못한 DB 오류: 트랜잭션은 이미 롤백됨
        flash(f"처리 중 DB 오류가 발생해 변경 사항을 모두 취소했습니다. ({e.sqlstate})", "error")
    return redirect(back)


@app.template_filter("dt")
def fmt_dt(v, f="%Y-%m-%d %H:%M"):
    return v.astimezone(KST).strftime(f) if isinstance(v, datetime) else ("" if v is None else v)


@app.template_filter("local")
def fmt_local(v):
    return v.astimezone(KST).strftime("%Y-%m-%dT%H:%M") if isinstance(v, datetime) else ""



# ------------------------------------------------------------------ 로그인

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        try:
            u = s.login(db(), request.form.get("login_id", ""), request.form.get("password", ""))
            session.clear()
            session["user"] = u.__dict__
            session["csrf"] = secrets.token_hex(16)
            nxt = request.args.get("next") or ""
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("index"))
        except AppError as e:
            flash(str(e), "error")
    return render_template("login.html")


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
@login_required
def index():
    return redirect(url_for("approvals") if current_user().role in ("APPROVER", "ADMIN")
                    else url_for("requests_list"))


# ------------------------------------------------------------------ 신청

@app.route("/requests")
@login_required
def requests_list():
    a = request.args
    try:
        page = max(to_int(a.get("page"), "페이지") or 1, 1)
        rows, total = s.search_change_requests(
            db(), device_id=to_int(a.get("device"), "장비 번호"), status=a.get("status") or None,
            change_type=a.get("type") or None, risk_level=a.get("risk") or None,
            keyword=a.get("keyword") or None, from_at=parse_dt(a.get("from")),
            to_at=parse_dt(a.get("to")), sort=a.get("sort") or "start", page=page, size=20)
    except AppError as e:
        flash(str(e), "error")
        rows, total, page = [], 0, 1
    pages = max((total + 19) // 20, 1)
    return render_template("requests.html", rows=rows, total=total, page=page, pages=pages,
                           devices=s.list_devices(db()), args=a)


@app.route("/requests/new", methods=["GET", "POST"])
@login_required
def request_new():
    me = current_user()
    if request.method == "POST":
        f = request.form
        try:
            rid = s.create_change_request(
                db(), me, to_int(f.get("device_id"), "장비") or 0, f.get("title", "").strip(),
                f.get("change_type", ""), f.get("risk_level", ""), parse_dt(f.get("start")),
                parse_dt(f.get("end")), f.get("description") or None, f.get("rollback_plan", ""))
            flash(f"신청했습니다. 신청 번호 #{rid}", "ok")
            return redirect(url_for("request_detail", rid=rid))
        except AppError as e:
            flash(str(e), "error")
    return render_template("request_form.html", devices=s.list_devices(db()), form=request.form,
                           req=None)


@app.route("/requests/<int:rid>")
@login_required
def request_detail(rid):
    try:
        d = s.get_change_detail(db(), rid)
    except s.NotFound:
        abort(404)
    conflicts = s.find_conflicts(db(), rid) if d["status"] == "PENDING" else []
    return render_template("request_detail.html", d=d, conflicts=conflicts)


@app.route("/requests/<int:rid>/edit", methods=["GET", "POST"])
@login_required
def request_edit(rid):
    me = current_user()
    try:
        d = s.get_change_detail(db(), rid)
    except s.NotFound:
        abort(404)
    if request.method == "POST":
        f = request.form
        try:
            s.update_change_request(
                db(), me, rid, to_int(f.get("version"), "버전") or 0, f.get("title", "").strip(),
                f.get("change_type", ""), f.get("risk_level", ""), parse_dt(f.get("start")),
                parse_dt(f.get("end")), f.get("description") or None, f.get("rollback_plan", ""))
            flash("수정했습니다.", "ok")
            return redirect(url_for("request_detail", rid=rid))
        except AppError as e:
            flash(str(e), "error")
    return render_template("request_form.html", devices=s.list_devices(db()), form=request.form,
                           req=d)


@app.post("/requests/<int:rid>/approve")
@login_required
def request_approve(rid):
    v = request.form.get("version", type=int)
    back = safe_back(request.form.get("back"), url_for("request_detail", rid=rid))
    return act(lambda: s.approve_change_request(db(), current_user(), rid, v,
                                                request.form.get("reason") or "승인"),
               f"#{rid} 승인했습니다.", back)


@app.post("/requests/<int:rid>/reject")
@login_required
def request_reject(rid):
    v = request.form.get("version", type=int)
    back = safe_back(request.form.get("back"), url_for("request_detail", rid=rid))
    return act(lambda: s.reject_change_request(db(), current_user(), rid, v, request.form.get("reason", "")),
               f"#{rid} 반려했습니다.", back)


@app.post("/requests/<int:rid>/cancel")
@login_required
def request_cancel(rid):
    return act(lambda: s.cancel_change_request(db(), current_user(), rid,
                                               request.form.get("reason") or "신청자 취소"),
               f"#{rid} 취소했습니다.", url_for("request_detail", rid=rid))


@app.post("/requests/<int:rid>/start")
@login_required
def request_start(rid):
    return act(lambda: s.start_change_work(db(), current_user(), rid),
               f"#{rid} 작업을 시작했습니다.", url_for("request_detail", rid=rid))


@app.post("/requests/<int:rid>/result")
@login_required
def request_result(rid):
    f = request.form
    return act(lambda: s.record_change_result(db(), current_user(), rid, f.get("outcome", ""),
                                              parse_dt(f.get("actual_start")), parse_dt(f.get("actual_end")),
                                              f.get("note") or None),
               f"#{rid} 작업 결과를 기록했습니다.", url_for("request_detail", rid=rid))


# ------------------------------------------------------------------ 승인 대기

@app.route("/approvals")
@login_required
def approvals():
    me = current_user()
    if me.role not in ("APPROVER", "ADMIN"):
        flash("승인 대기 목록은 승인자만 볼 수 있습니다.", "error")
        return redirect(url_for("requests_list"))
    page = max(request.args.get("page", 1, type=int), 1)
    rows = s.list_pending_approvals(db(), me, page=page, size=20)
    return render_template("approvals.html", rows=rows, page=page)


# ------------------------------------------------------------------ 장비·일정·통계

@app.route("/devices", methods=["GET", "POST"])
@login_required
def devices():
    me = current_user()
    if request.method == "POST":
        f = request.form
        try:
            i = s.create_device(db(), me, f.get("hostname", "").strip(), f.get("device_type", ""),
                                f.get("mgmt_ip", "").strip(), f.get("location") or None,
                                to_int(f.get("dept_id"), "부서") or 0)
            flash(f"장비를 등록했습니다. 장비 번호 {i}", "ok")
            return redirect(url_for("devices"))
        except AppError as e:
            flash(str(e), "error")
    a = request.args
    rows = s.list_devices(db(), to_int(a.get("dept")) if a.get("dept") else None, a.get("type") or None)
    depts = db().execute("SELECT dept_id, dept_name FROM department ORDER BY dept_id").fetchall()
    return render_template("devices.html", rows=rows, depts=depts, args=a, form=request.form)


@app.route("/devices/<int:device_id>/schedule")
@login_required
def schedule(device_id):
    today = datetime.now(KST).replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        start = parse_dt(request.args.get("from")) or today - timedelta(days=3)
        end = parse_dt(request.args.get("to")) or today + timedelta(days=14)
    except AppError as e:
        flash(str(e), "error")
        start, end = today - timedelta(days=3), today + timedelta(days=14)
    dev = next((d for d in s.list_devices(db()) if d["device_id"] == device_id), None)
    if dev is None:
        abort(404)
    rows = s.get_device_schedule(db(), device_id, start, end)
    days = {}
    for r in rows:
        days.setdefault(r["start_at"].astimezone(KST).date(), []).append(r)
    return render_template("schedule.html", dev=dev, days=days, start=start, end=end, rows=rows)


@app.route("/stats")
@login_required
def stats():
    today = datetime.now(KST).replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        start = parse_dt(request.args.get("from")) or today - timedelta(days=180)
        end = parse_dt(request.args.get("to")) or today + timedelta(days=1)
    except AppError as e:
        flash(str(e), "error")
        start, end = today - timedelta(days=180), today + timedelta(days=1)
    st = s.get_change_stats(db(), start, end)
    months = {}
    for r in st["monthly"]:
        m = months.setdefault(r["month"], {"total": 0, "approved": 0, "by_type": {}})
        m["total"] += r["request_count"]
        m["approved"] += r["approved_count"]
        m["by_type"][r["change_type"]] = r["request_count"]
    peak = max((m["total"] for m in months.values()), default=1)
    return render_template("stats.html", months=months, peak=peak, success=st["success_by_type"],
                           start=start, end=end)


@app.errorhandler(404)
def not_found(_e):
    return render_template("error.html", code=404, message="찾는 페이지나 신청이 없습니다."), 404


@app.errorhandler(400)
def bad_request(e):
    return render_template("error.html", code=400, message=e.description), 400
