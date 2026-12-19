"""ChangeGate 명령줄 도구 (시연·테스트용). 웹 화면(Flask)과 같은 services 함수를 호출한다.

사용 예:
  export CG_DSN="dbname=changegate"  CG_PASSWORD=changegate123
  python -m changegate.cli --user park_req request 1 "펌웨어 업그레이드" PATCH HIGH \
      "2026-12-20 02:00" "2026-12-20 04:00" --rollback "이전 이미지로 재부팅"
  python -m changegate.cli --user kim_approver approve 3 --version 1
"""
import argparse
import getpass
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

from . import services as s
from .db import AppError, connect

KST = ZoneInfo("Asia/Seoul")


def dt(text: str) -> datetime:
    """입력 시각은 서버 시간대와 관계없이 한국 시간으로 해석한다."""
    return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=KST)


def fmt(v):
    return f"{v:%Y-%m-%d %H:%M}" if isinstance(v, datetime) else ("" if v is None else str(v))


def table(rows, cols):
    if not rows:
        print("(결과 없음)")
        return
    widths = [max(len(c), *(len(fmt(r[c])) for r in rows)) for c in cols]
    print("  ".join(c.ljust(w) for c, w in zip(cols, widths)))
    for r in rows:
        print("  ".join(fmt(r[c]).ljust(w) for c, w in zip(cols, widths)))


def main(argv=None):
    p = argparse.ArgumentParser(prog="changegate")
    p.add_argument("--user", required=True, help="로그인 아이디")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("device-add"); a.add_argument("hostname"); a.add_argument("type")
    a.add_argument("ip"); a.add_argument("dept", type=int); a.add_argument("--location")
    a = sub.add_parser("devices"); a.add_argument("--dept", type=int); a.add_argument("--type")
    a = sub.add_parser("request"); a.add_argument("device", type=int); a.add_argument("title")
    a.add_argument("change_type"); a.add_argument("risk"); a.add_argument("start", type=dt)
    a.add_argument("end", type=dt); a.add_argument("--rollback", required=True); a.add_argument("--desc")
    a = sub.add_parser("edit"); a.add_argument("id", type=int); a.add_argument("--version", type=int, required=True)
    a.add_argument("--start", type=dt, required=True); a.add_argument("--end", type=dt, required=True)
    a = sub.add_parser("cancel"); a.add_argument("id", type=int); a.add_argument("--reason", default="신청자 취소")
    a = sub.add_parser("pending")
    a = sub.add_parser("approve"); a.add_argument("id", type=int); a.add_argument("--version", type=int, required=True)
    a = sub.add_parser("reject"); a.add_argument("id", type=int); a.add_argument("--version", type=int, required=True)
    a.add_argument("--reason", required=True)
    a = sub.add_parser("start"); a.add_argument("id", type=int)
    a = sub.add_parser("result"); a.add_argument("id", type=int); a.add_argument("outcome")
    a.add_argument("actual_start", type=dt); a.add_argument("actual_end", type=dt); a.add_argument("--note")
    a = sub.add_parser("search"); a.add_argument("--device", type=int); a.add_argument("--status")
    a.add_argument("--type"); a.add_argument("--risk"); a.add_argument("--keyword")
    a.add_argument("--from", dest="from_at", type=dt); a.add_argument("--to", dest="to_at", type=dt)
    a.add_argument("--sort", default="start"); a.add_argument("--page", type=int, default=1)
    a = sub.add_parser("schedule"); a.add_argument("device", type=int)
    a.add_argument("from_at", type=dt); a.add_argument("to_at", type=dt)
    a = sub.add_parser("stats"); a.add_argument("from_at", type=dt); a.add_argument("to_at", type=dt)
    a = sub.add_parser("show"); a.add_argument("id", type=int)
    args = p.parse_args(argv)

    password = os.environ.get("CG_PASSWORD") or getpass.getpass("비밀번호: ")
    try:
        with connect() as conn:
            me = s.login(conn, args.user, password)
            c = args.cmd
            if c == "device-add":
                i = s.create_device(conn, me, args.hostname, args.type, args.ip, args.location, args.dept)
                print(f"장비 등록 완료: device_id={i}")
            elif c == "devices":
                table(s.list_devices(conn, args.dept, args.type),
                      ["device_id", "hostname", "device_type", "mgmt_ip", "dept_name", "status"])
            elif c == "request":
                i = s.create_change_request(conn, me, args.device, args.title, args.change_type, args.risk,
                                            args.start, args.end, args.desc, args.rollback)
                print(f"신청 완료: request_id={i}, 상태=PENDING, version=1")
            elif c == "edit":
                d = s.get_change_detail(conn, args.id)
                v = s.update_change_request(conn, me, args.id, args.version, d["title"], d["change_type"],
                                            d["risk_level"], args.start, args.end, d["description"],
                                            d["rollback_plan"])
                print(f"수정 완료: request_id={args.id}, version={v}")
            elif c == "cancel":
                s.cancel_change_request(conn, me, args.id, args.reason)
                print(f"취소 완료: request_id={args.id}")
            elif c == "pending":
                table(s.list_pending_approvals(conn, me),
                      ["request_id", "hostname", "title", "start_at", "end_at", "version", "has_conflict"])
            elif c == "approve":
                s.approve_change_request(conn, me, args.id, args.version)
                print(f"승인 완료: request_id={args.id}")
            elif c == "reject":
                s.reject_change_request(conn, me, args.id, args.version, args.reason)
                print(f"반려 완료: request_id={args.id}")
            elif c == "start":
                s.start_change_work(conn, me, args.id)
                print(f"작업 시작: request_id={args.id}, 상태=IN_PROGRESS")
            elif c == "result":
                s.record_change_result(conn, me, args.id, args.outcome, args.actual_start, args.actual_end, args.note)
                print(f"결과 기록 완료: request_id={args.id}, 결과={args.outcome}")
            elif c == "search":
                rows, total = s.search_change_requests(conn, device_id=args.device, status=args.status,
                                                       change_type=args.type, risk_level=args.risk,
                                                       keyword=args.keyword, from_at=args.from_at,
                                                       to_at=args.to_at, sort=args.sort, page=args.page)
                print(f"총 {total}건 (page {args.page})")
                table(rows, ["request_id", "hostname", "title", "status", "risk_level", "start_at"])
            elif c == "schedule":
                table(s.get_device_schedule(conn, args.device, args.from_at, args.to_at),
                      ["request_id", "title", "status", "start_at", "end_at", "requester_name"])
            elif c == "stats":
                st = s.get_change_stats(conn, args.from_at, args.to_at)
                table(st["monthly"], ["month", "change_type", "request_count", "approved_count"])
                print()
                table(st["success_by_type"], ["device_type", "total", "success", "success_rate"])
            elif c == "show":
                d = s.get_change_detail(conn, args.id)
                print(f"#{d['request_id']} [{d['status']}] {d['title']}  ({d['hostname']})  version={d['version']}")
                print(f"  작업 시간: {fmt(d['start_at'])} ~ {fmt(d['end_at'])}")
                print(f"  신청자: {d['requester_name']}  승인자: {d['approver_name'] or '-'}")
                table(d["history"], ["changed_at", "from_status", "to_status", "changed_by_name", "reason"])
    except AppError as e:
        print(f"오류: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
